import pytest
from app import app, db, init_db

@pytest.fixture
def web(tmp_path):
    app.config.update(TESTING=True, DATABASE=str(tmp_path / "t.db"))
    with app.app_context():
        init_db()
    return app.test_client()

def post(web, url, **dados):
    web.get("/")
    with web.session_transaction() as s:
        dados["csrf"] = s["csrf"]
    return web.post(url, data=dados)

def test_areas_protegidas(web):
    assert web.get("/admin").status_code == 302
    assert web.get("/meus-pedidos").status_code == 302

def test_cliente_cadastra_e_pede(web):
    post(web, "/cadastro", nome="Ana Teste", cpf="529.982.247-25", telefone="81999990000", endereco="Rua A, 1", senha="teste1234")
    post(web, "/entrar", cpf="52998224725", senha="teste1234")
    post(web, "/pedir/4", qtd="50")
    with app.app_context():
        assert db().execute("SELECT total FROM pedidos").fetchone()[0] == 7500
    assert web.get("/admin").status_code == 302
