"""Monitor do Galaxy A57 128 GB (monitor/galaxy_a57.py), com páginas e postagens reais de dezembro de 2026."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

import pytest

from monitor import a57_posts, config
from monitor import galaxy_a57 as g

FIX = Path(__file__).parent / "fixtures"
POSTS = json.loads((FIX / "a57_postagens_2026-12.json").read_text(encoding="utf-8"))


def _texto(nome: str) -> str:
    return (FIX / nome).read_text(encoding="utf-8")


def _item(**k) -> g.Item:
    base = dict(fonte="magalu", tipo="loja", loja="Magazine Luiza", titulo="Galaxy A57 128GB", url="https://x/p/1",
                id="1", pix=2069.10, cartao=2299.0, parcelas=10, sem_juros=True, vendedor="Magalu",
                vendedor_id="magazineluiza")
    return g.Item(**{**base, **k})


def _post(**k) -> g.Item:
    base = dict(fonte="telegram", tipo="post", loja="Mercado Livre", titulo="Galaxy A57 128GB", url="https://t.me/c/1",
                id="c/1", pix=1600.0, publicado=g.agora().isoformat())
    return g.Item(**{**base, **k})


@pytest.fixture
def telegram(monkeypatch, tmp_path):
    """Troca o envio por uma lista e os arquivos de estado por temporários."""
    env = []
    monkeypatch.setattr(g.notificar, "enviar", lambda t, silencioso=False, limite=4000: env.append((t, silencioso)) or True)
    monkeypatch.setattr(config, "TELEGRAM_BOT_TOKEN", "x")
    monkeypatch.setattr(g, "ARQ_ESTADO", tmp_path / "estado.json")
    monkeypatch.setattr(g, "ARQ_TEMP", tmp_path / "tmp.json")
    return env


# ---------- título ----------

@pytest.mark.parametrize("titulo,ref,esperado", [
    ("Smartphone Samsung Galaxy A57 128GB Azul Escuro", "5G + Fone de Ouvido Bluetooth Samsung Buds Core", ("combo", ["Buds Core"])),
    ("Smartphone Samsung Galaxy A57 128GB Cinza", "5G + Smartband Samsung Galaxy Fit3 Grafite", ("combo", ["Fit3"])),
    ("A57 5G (128GB) - Cinza + Watch9 LTE 44 mm - Grafite", "", ("combo", ["Watch9"])),
    ('Celular Samsung Galaxy A57 5G 128GB, 8GB RAM, Câmera 50MP, Super AMOLED 6.7"', "", ("aparelho", [])),
    ("Smartphone Samsung A57 EE Cinza 5G 8 256 SM-A576BZACLEB", "", ("256gb", [])),
    ("Galaxy A57 5G (256GB) - Cinza + Galaxy Watch8 BT 44mm", "", ("256gb", [])),
    ("Usado: Galaxy A57 128GB Azul Escuro Excelente - Trocafy - SAMSUNG", "", ("usado", [])),
    ("Kit Capa TPU + Película 3D Vidro para Samsung Galaxy A57 5G 128GB", "", ("acessorio", [])),
    ("Carregador Samsung Galaxy A07 A17 A57 128GB", "", ("acessorio", [])),
    ("Galaxy A37 5G (128GB) - Preto + Galaxy Watch8 BT 40mm", "", ("outro", [])),
    ("Samsung Galaxy A57 5G Cinza", "", ("sem_memoria", [])),
])
def test_classifica(titulo, ref, esperado):
    assert g.classifica(titulo, ref) == esperado


def test_classifica_pelo_ean():
    assert g.classifica("Samsung Galaxy A57 5G Cinza", ean="7892509149495")[0] == "aparelho"
    assert g.classifica("Samsung Galaxy A57 5G 128GB", ean="7892509149181")[0] == "256gb"


# ---------- lojas ----------

def test_magalu_acha_o_combo_escondido_e_recusa_o_usado():
    prods = json.loads(_texto("a57_magalu_categoria_2026-12-30.json"))
    assert any("Trocafy" in p["title"] for p in prods)          # o usado está na página...
    itens = [i for i in map(g.item_magalu, prods) if i]
    assert itens and not any("Trocafy" in i.titulo or "Usado" in i.titulo for i in itens)   # ...e não passa
    fone = next(i for i in itens if i.url.endswith("/p/239222200/te/ga57/"))
    assert (fone.combo, fone.pix, fone.cartao, fone.parcelas, fone.sem_juros) == (["Buds Core"], 2113.2, 2348.0, 10, True)
    assert fone.valor_acessorio and fone.valor_acessorio < 400
    assert fone.url.startswith("https://www.magazineluiza.com.br/") and "canaltech" not in fone.url
    assert min(i.pix for i in itens if i.pix) > g.ALVO_PIX       # em 30/12 nada batia a meta


def test_vitrine_do_mercado_livre():
    itens = {i.id: i for i in map(g.item_ml, g.cartoes_ml(_texto("a57_ml_vitrine_2026-12-30.html"))) if i}
    cinza = itens["MLB5348390883"]
    assert (cinza.pix, cinza.cartao, cinza.parcelas, cinza.sem_juros) == (1998.9, 2221.0, 10, True)
    assert g.confiavel(cinza)
    assert "item_id%3AMLB5348390883" in cinza.url


def test_kabum():
    itens = g.itens_kabum(_texto("a57_kabum_busca_2026-12-30.html"))
    i = next(i for i in itens if i.id == "1032820")
    assert (i.pix, i.cartao, i.parcelas, i.vendedor) == (2069.1, 2299.0, 10, "Magalu")
    assert g.confiavel(i) and all("256" not in x.titulo for x in itens)


def test_vtex_so_128gb():
    dados = json.loads(_texto("a57_vtex_casaevideo_2026-12-30.json"))
    itens = g.itens_vtex(dados, "Casa&Video", "https://www.casaevideo.com.br", "vtex")
    assert itens and all(i.pix <= i.cartao and "/p" in i.url for i in itens)


# ---------- postagens ----------

@pytest.mark.parametrize("post,esperado", [
    ("hardmob_promo/505747", (1904.37, None, 128, [], None)), ("pechinchou/244547", (2168.0, None, 128, ["Watch9"], "KFMELI")),
    ("pechinchou/243465", (None, 1692.0, 128, [], "BLACKAE6")), ("urubupromo/45006", (2213.0, None, 128, ["Watch9"], "AQUITEMPROMO")),
    ("achadosdotb/14873", None), ("achadosdotb/12608", (2077.0, None, 128, ["Watch8"], "BLACKHOJE")),
    ("xaviertechpromo/468441", None), ("xaviertechpromo/463028", None),
    ("IskandarSouza/201322", (1554.0, None, 128, [], "7CJMELI")),
    ("promobyteoficial/163266", (1643.2, 1848.0, 128, ["Fit3"], "MAGALU200")),
    ("LOOPechinchas/6567", (1682.99, 1869.99, 128, [], None)), ("LOOPechinchas/6262", (1619.19, 1999.0, 128, [], "MELHOROFERTA")),
    ("xaviertechpromo/488596", (2091.01, None, 256, [], None)),
])
def test_extrator_de_postagem(post, esperado):
    r = a57_posts.extrai(POSTS[post]["texto"])
    assert (r and (r["pix"], r["cartao"], r["capacidade"], r["combo"], r["cupom"])) == esperado


def _da_postagem(post: str) -> list[g.Item]:
    m = POSTS[post]
    return g.itens_do_texto(m["texto"], "telegram", post, f"https://t.me/{post}", m["publicado"], m["links"])


def test_postagem_vira_nivel_certo():
    assert g.nivel(_da_postagem("promobyteoficial/163266")[0], 2000) == "certa"
    assert g.metas(_da_postagem("promobyteoficial/163266")[0]) == ["pix", "parcelado"]
    assert g.nivel(_da_postagem("tecnoarthardware/55138")[0], 2000) == "certa"        # R$ 1.849 em 12x sem juros
    assert g.nivel(_da_postagem("achadosdotb/12021")[0], 2000) == "possivel"          # R$ 1.799 sem dizer a forma
    assert g.nivel(_da_postagem("IskandarSouza/201177")[0], 2000) == "possivel"       # usa moedas do AliExpress
    assert g.nivel(_da_postagem("hardmob_promo/505747")[0], 2000) == ""
    assert _da_postagem("xaviertechpromo/488596") == []                               # 256 GB


def test_postagem_de_site_com_parcelado_no_titulo():
    i = g._de_site("promobit", 1, "Samsung Galaxy A57 5G 128GB em 10x sem juros", 1850, "Magalu", "https://p", "")[0]
    assert (i.pix, i.cartao, i.parcelas, i.sem_juros, i.loja) == (None, 1850.0, 10, True, "Magazine Luiza")
    i = g._de_site("canaltech", 2, "Samsung Galaxy A57, 128 GB | CUPOM + PIX", 1587.14, "Amazon", "https://p", "")[0]
    assert (i.pix, i.pix_escrito) == (1587.14, True)


# ---------- metas e confiança ----------

@pytest.mark.parametrize("k,esperado", [
    (dict(pix=1700.0, cartao=2100.0), ["pix"]), (dict(pix=1700.01, cartao=2100.0), []),
    (dict(pix=1750.0, cartao=1900.0), ["parcelado"]), (dict(pix=1750.0, cartao=1900.01), []),
    (dict(pix=1750.0, cartao=1850.0, sem_juros=False), []), (dict(pix=1750.0, cartao=1850.0, parcelas=1), []),
])
def test_metas(k, esperado):
    assert g.metas(_item(**k)) == esperado


def test_vendedor_desconhecido_muito_barato_e_suspeito():
    ruim = dict(vendedor="Loja Nova", vendedor_id="lojanova123")
    assert g.nivel(_item(pix=1300.0, **ruim), 2000) == "suspeita"
    assert g.nivel(_item(pix=1680.0, **ruim), 2000) == "certa"
    assert "avaliações" in g.mensagem_alerta(_item(pix=1680.0, **ruim), "certa")
    assert g.nivel(_item(pix=1300.0), 2000) == "certa"          # a própria loja: promoção de verdade
    # o nome é escolhido pelo vendedor: no Magalu só o id vale
    assert not g.confiavel(_item(vendedor="Magalu", vendedor_id="outra"))


def test_comparador_nunca_e_certo():
    z = _item(fonte="zoom", tipo="comparador", loja="Amazon", vendedor="", vendedor_id="", pix=1650.0, sem_juros=None)
    assert g.nivel(z, 2000) == "possivel"
    assert "comparador" in g.mensagem_alerta(z, "possivel")


def test_cupom_da_pagina_pode_levar_a_meta():
    i = _item(pix=1843.2, cartao=2048.0, cupom="MAGALU200", desconto_cupom=("absolute", 200.0))
    assert g.nivel(i, 2000) == "possivel" and "MAGALU200" in g.mensagem_alerta(i, "possivel")
    assert g.nivel(_item(cupom="X10", desconto_cupom=("absolute", 10.0)), 2000) == ""


# ---------- repetição ----------

def test_a_mesma_promocao_avisa_uma_vez(telegram):
    e: dict = {}
    assert g.avisar([_post(), _post(id="d/9", pix=1600.5), _post(id="e/2", loja="?")], e, 2000) == 1
    assert g.avisar([_post(id="f/3")], e, 2000) == 0                 # outro canal, mesmo preço
    assert g.avisar([_post(id="g/4", combo=["Fit3"], pix=1601.0)], e, 2000) == 0   # o mesmo combo sem citar o acessório
    assert g.avisar([_post(id="h/5", pix=1500.0)], e, 2000) == 1     # caiu mais
    assert g.avisar([_post(id="i/6", loja="Shopee", pix=1650.0)], e, 2000) == 1    # outra loja
    assert not any(silencioso for _, silencioso in telegram)


def test_possivel_vira_certa(telegram):
    e: dict = {}
    assert g.avisar([_post(pix=1690.0, capacidade_ok=False)], e, 2000) == 1
    assert telegram[-1][1] is True                                   # a dúvida vai sem som
    assert g.avisar([_post(pix=1690.0)], e, 2000) == 1
    assert telegram[-1][1] is False


def test_volta_a_avisar_depois_do_silencio(telegram):
    e: dict = {}
    g.avisar([_item(pix=1650.0)], e, 2000)
    e["avisos"][0]["visto"] = (g.agora() - timedelta(hours=g.SILENCIO_H + 1)).isoformat()
    assert g.avisar([_item(pix=1650.0)], e, 2000) == 1


def test_postagem_velha_nao_avisa(telegram):
    velho = (g.agora() - timedelta(hours=g.POST_MAX_H + 1)).isoformat()
    assert g.avisar([_post(publicado=velho), _post(publicado="")], {}, 2000) == 0


def test_falha_no_envio_tenta_de_novo(telegram, monkeypatch):
    e: dict = {}
    monkeypatch.setattr(g.notificar, "enviar", lambda *a, **k: False)
    assert g.avisar([_post()], e, 2000) == 0 and not e.get("avisos")


# ---------- menor preço, resumo e rodada ----------

def test_menor_preco_so_avisa_queda_relevante(telegram):
    e: dict = {}
    assert g.atualizar_minimos([_item()], e) == []                   # a primeira leitura só guarda
    assert g.atualizar_minimos([_item(pix=2050.0)], e) == []         # menos de 2%
    assert len(g.atualizar_minimos([_item(pix=2020.0)], e)) == 1     # soma das quedas passou de 2%
    assert g.atualizar_minimos([_item(pix=1500.0, vendedor="Z", vendedor_id="z")], e) == []   # vendedor desconhecido
    assert g.atualizar_minimos([_item(pix=1650.0)], e) == []         # já saiu no 🎯
    assert e["minimo"]["aparelho"]["pix"] == 1650.0


def test_resumo_cabe_no_telegram_e_nao_quebra_a_marcacao():
    itens = [i for i in map(g.item_magalu, json.loads(_texto("a57_magalu_categoria_2026-12-30.json"))) if i and i.pix]
    itens += g.itens_kabum(_texto("a57_kabum_busca_2026-12-30.html"))
    itens += [_post(id=f"canal/{n}", pix=1700.0 + 20 * n, loja="Loja <b>") for n in range(9)]
    t = g.mensagem_resumo(itens, {"minimo": {"aparelho": {"pix": 1998.9, "loja": "Mercado Livre", "quando": "30/12"}}}, ["Zoom"])
    assert g.visivel(t) <= 3900 and len(t) <= g.LIMITE_BRUTO
    for tag in ("b", "a", "code"):
        assert t.count(f"<{tag}>") + t.count(f"<{tag} ") == t.count(f"</{tag}>")
    assert "Loja &lt;b&gt;" in t and "faltam" in t and "Sem resposta agora: Zoom" in t
    assert "Trocafy" not in t


def test_resumo_quando_a_meta_foi_batida():
    assert "Tem loja na meta agora" in g.mensagem_resumo([_item(pix=1650.0)], {}, [])


def test_corta_por_linha_inteira():
    t = g._corta([f"<b>linha {n}</b> " + "x" * 90 for n in range(100)])
    assert g.visivel(t) <= 3900 and t.count("<b>") == t.count("</b>") and "linha 99" in t


def test_rodada_completa(telegram, monkeypatch):
    def quebra():
        raise RuntimeError("fora do ar")

    monkeypatch.setattr(g, "FONTES", {"Magazine Luiza": (lambda: [_item()], 0), "KaBuM!": (quebra, 0)})
    assert g.rodar() == 0
    assert len(telegram) == 1 and "resumo de" in telegram[0][0] and "Sem resposta agora: KaBuM!" in telegram[0][0]
    assert g.rodar() == 0 and len(telegram) == 1                     # sem novidade: silêncio
    monkeypatch.setattr(g, "FONTES", {"Magazine Luiza": (lambda: [_item(pix=1650.0)], 0)})
    assert g.rodar() == 0 and len(telegram) == 2 and "bateu a meta (Pix)" in telegram[1][0]
    antes = g.ARQ_ESTADO.read_text(encoding="utf-8")
    assert g.rodar() == 0 and len(telegram) == 2
    assert g.ARQ_ESTADO.read_text(encoding="utf-8") == antes         # nada mudou: o arquivo não gera commit


def test_nada_responde_avisa_uma_vez(telegram, monkeypatch):
    monkeypatch.setattr(g, "FONTES", {"Zoom": (lambda: 1 / 0, 0)})
    assert [g.rodar() for _ in range(14)] == [1] * 14
    assert len(telegram) == 1 and "nenhuma loja" in telegram[0][0]


def test_intervalo_por_fonte(telegram, monkeypatch):
    n = []
    monkeypatch.setattr(g, "FONTES", {"Zoom": (lambda: n.append(1) or [_item()], 30), "Magazine Luiza": (lambda: [_item()], 0)})
    g.rodar(), g.rodar()
    assert len(n) == 1


def test_o_estado_publico_so_tem_precos(telegram, monkeypatch):
    monkeypatch.setattr(g, "FONTES", {"Magazine Luiza": (lambda: [_item()], 0)})
    g.rodar()
    assert set(json.loads(g.ARQ_ESTADO.read_text(encoding="utf-8"))) <= {"avisos", "inicio", "minimo", "ofertas", "resumo"}
