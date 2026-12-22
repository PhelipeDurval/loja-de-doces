import os, re, secrets, sqlite3
from getpass import getpass
from functools import wraps
from flask import Flask, abort, flash, g, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

STATUS = ["recebido", "confirmado", "em produção", "pronto", "entregue", "cancelado"]
app = Flask(__name__)
app.config.update(SECRET_KEY=os.environ.get("SECRET_KEY") or secrets.token_hex(32),
                  DATABASE=os.environ.get("DATABASE", "loja.db"), SESSION_COOKIE_SAMESITE="Lax")
app.jinja_env.filters["reais"] = lambda c: f"R$ {c / 100:.2f}".replace(".", ",")

def db():
    if "db" not in g:
        g.db = sqlite3.connect(app.config["DATABASE"])
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db

@app.teardown_appcontext
def fechar(_):
    if "db" in g:
        g.pop("db").close()

def q(sql, *args):
    return db().execute(sql, args).fetchall()

def gravar(sql, *args):
    with db():
        return db().execute(sql, args)

def init_db():
    with app.open_resource("schema.sql") as f:
        db().executescript(f.read().decode())

def digitos(texto):
    return re.sub(r"\D", "", texto or "")

def cpf_valido(cpf):
    if len(cpf) != 11 or cpf == cpf[0] * 11:
        return False
    return all(sum(int(cpf[i]) * (n + 1 - i) for i in range(n)) * 10 % 11 % 10 == int(cpf[n]) for n in (9, 10))

@app.cli.command("setup")
def setup():
    """Cria o banco e o administrador."""
    init_db()
    usuario, senha = input("Usuário admin: "), getpass("Senha (mín. 8, não aparece): ")
    if len(senha) < 8:
        raise SystemExit("Senha curta demais.")
    gravar("INSERT INTO admins (usuario, senha) VALUES (?, ?)", usuario, generate_password_hash(senha))

@app.before_request
def csrf():
    if request.method == "POST":
        token = session.get("csrf")
        if not token or not secrets.compare_digest(token, request.form.get("csrf", "")):
            abort(400)

@app.context_processor
def contexto():
    session.setdefault("csrf", secrets.token_hex(16))
    return {"STATUS": STATUS}

def exige(papel):
    def decorar(view):
        @wraps(view)
        def wrapper(*a, **kw):
            if session.get("papel") != papel:
                return redirect(url_for("entrar_admin" if papel == "admin" else "entrar"))
            return view(*a, **kw)
        return wrapper
    return decorar

def autenticar(papel, tabela, campo, valor):
    chave = f"falha {papel} {valor}"
    falhas = q("SELECT COUNT(*) FROM auditoria WHERE acao = ? AND em > datetime('now', '-15 minutes')", chave)[0][0]
    linhas = q(f"SELECT * FROM {tabela} WHERE {campo} = ?", valor)  # tabela e campo vêm do código
    if falhas < 5 and linhas and check_password_hash(linhas[0]["senha"], request.form.get("senha", "")):
        session.clear()
        session.update(papel=papel, id=linhas[0]["id"])
        return True
    gravar("INSERT INTO auditoria (acao) VALUES (?)", chave)
    flash("Muitas tentativas. Aguarde 15 minutos." if falhas >= 5 else "Dados incorretos.")
    return False

@app.route("/")
def loja():
    return render_template("loja.html", produtos=q("SELECT * FROM produtos ORDER BY categoria, preco"))

@app.route("/cadastro", methods=["GET", "POST"])
def cadastro():
    if request.method == "POST":
        f = request.form
        nome, endereco, senha = f.get("nome", "").strip(), f.get("endereco", "").strip(), f.get("senha", "")
        cpf, fone = digitos(f.get("cpf")), digitos(f.get("telefone"))
        if not (nome and endereco and cpf_valido(cpf) and len(fone) in (10, 11) and len(senha) >= 8):
            flash("Confira: CPF válido, telefone com DDD e senha com 8 ou mais caracteres.")
        else:
            try:
                gravar("INSERT INTO clientes (nome, cpf, telefone, whatsapp, endereco, senha) VALUES (?,?,?,?,?,?)",
                       nome, cpf, fone, int("whatsapp" in f), endereco, generate_password_hash(senha))
                flash("Cadastro feito. Agora é só entrar.")
                return redirect(url_for("entrar"))
            except sqlite3.IntegrityError:
                flash("Não foi possível cadastrar. Se já tem conta, faça o login.")
    return render_template("acesso.html", tipo="cadastro")

@app.route("/entrar", methods=["GET", "POST"])
def entrar():
    if request.method == "POST" and autenticar("cliente", "clientes", "cpf", digitos(request.form.get("cpf"))):
        return redirect(url_for("loja"))
    return render_template("acesso.html", tipo="cliente")

@app.route("/admin/entrar", methods=["GET", "POST"])
def entrar_admin():
    if request.method == "POST" and autenticar("admin", "admins", "usuario", request.form.get("usuario", "")[:50]):
        return redirect(url_for("admin"))
    return render_template("acesso.html", tipo="admin")

@app.post("/sair")
def sair():
    session.clear()
    return redirect(url_for("loja"))

@app.post("/pedir/<int:pid>")
@exige("cliente")
def pedir(pid):
    qtd = request.form.get("qtd", type=int)
    produto = q("SELECT * FROM produtos WHERE id = ?", pid)
    if not produto or not qtd or not 1 <= qtd <= 500:
        abort(400)
    p = produto[0]
    gravar("INSERT INTO pedidos (cliente_id, produto, qtd, total) VALUES (?,?,?,?)",
           session["id"], p["nome"], qtd, p["preco"] * qtd)  # preço sempre vem do banco
    flash("Pedido enviado.")
    return redirect(url_for("meus_pedidos"))

@app.route("/meus-pedidos")
@exige("cliente")
def meus_pedidos():
    return render_template("pedidos.html", pedidos=q("SELECT * FROM pedidos WHERE cliente_id = ? ORDER BY id DESC", session["id"]))

@app.route("/admin")
@exige("admin")
def admin():
    return render_template("admin.html",
        pedidos=q("SELECT p.*, c.nome, c.telefone, c.whatsapp, c.endereco FROM pedidos p JOIN clientes c ON c.id = p.cliente_id ORDER BY p.id DESC"),
        clientes=q("SELECT * FROM clientes ORDER BY nome"))

@app.post("/admin/pedido/<int:pid>")
@exige("admin")
def atualizar(pid):
    status, feito = request.form.get("status"), request.form.get("feito", type=int)
    if status not in STATUS or feito is None:
        abort(400)
    gravar("UPDATE pedidos SET status = ?, feito = MAX(0, MIN(?, qtd)) WHERE id = ?", status, feito, pid)
    gravar("INSERT INTO auditoria (acao) VALUES (?)", f"admin {session['id']} alterou pedido {pid}: {status}")
    return redirect(url_for("admin"))
