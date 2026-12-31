"""Monitor do Galaxy A57 128 GB (monitor/galaxy_a57.py), com páginas e postagens reais de dezembro de 2026."""

from __future__ import annotations

import json
import subprocess
from datetime import datetime, timedelta, timezone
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
    # o cartão em destaque mostra o preço do cartão de crédito; o do Pix só vem nos metadados
    destaque = itens["MLB5335962655"]
    assert (destaque.pix, destaque.cartao, destaque.parcelas, destaque.sem_juros) == (1904.36, 2115.0, 10, True)


def test_mercado_livre_com_cupom_no_anuncio():
    card = next(c for c in g.cartoes_ml(_texto("a57_ml_vitrine_2026-12-30.html")) if c["metadata"].get("id") == "MLB5335962655")
    trilha = card["metadata"]["tracks"]["price"]
    trilha["price"] = 1650.0
    trilha["promotions"][0]["campaigns"].append({"id": "1", "type": "SELLER_COUPON"})
    i = g.item_ml(card)
    assert (i.pix, i.pix_escrito) == (1650.0, True) and g.nivel(i, 2000) == "certa"
    assert "ativar o cupom" in g.mensagem_alerta(i, "certa")
    trilha["promotions"][0]["campaigns"] = [{"id": "1", "type": "SELLER_COUPON"}]
    i = g.item_ml(card)
    assert not i.pix_escrito and "no Pix" not in g.mensagem_alerta(i, "possivel") and "com cupom" in g._precos(i)


def test_zoom_leva_a_oferta_da_busca():
    produto = {"hits": [{"offer_id": 1, "name": "Samsung Galaxy A57 128GB", "seller": {"name": "Magazine Luiza", "id": 5},
                         "sales_condition": {"price": 2100, "installments": [{"amount_months": 10}], "total_price": 2300}}]}
    busca = {"hits": [{"type": "offer", "sourceId": 2, "name": "Samsung Galaxy A57 128GB", "merchantName": "Amazon",
                       "merchantId": 9, "price": 1799, "url": "/lead?oid=2"}]}
    a, b = g.itens_zoom(produto, busca)
    assert a.url == g.PAG_ZOOM and b.url == "https://www.zoom.com.br/lead?oid=2"
    assert g.nivel(a, 2000) == "" and g.nivel(b, 2000) == "possivel"      # não diz se vale parcelado
    assert "pelo Zoom" in g.mensagem_alerta(b, "possivel")


def test_vendedor_que_esconde_terceiros_nao_e_conhecido():
    k = dict(fonte="vtex", vendedor_id="")
    assert not g.confiavel(_item(loja="Casa&Video", vendedor="WEBCONTINENTAL MARKETPLACE", **k))
    assert g.confiavel(_item(loja="Angeloni", vendedor="Loja Zema Oficial", **k))
    assert g.confiavel(_item(vendedor="Lojas MM", vendedor_id="lojasmm"))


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


@pytest.mark.parametrize("post,esperado", [
    # (loja, pix, total parcelado, vezes, sem juros, o texto diz Pix?, nível)
    ("pechinchou/243465", ("AliExpress", None, 1692.0, 12, None, False, "certa")),          # "R$ 1.692 Parcelado" + "12 VEZES"
    ("ofertasmundoconectado/41709", ("?", 1676.0, 1676.0, 12, True, False, "certa")),       # "em até 12x sem juros!" embaixo
    ("pelandobr/101874", ("Samsung", 1599.0, 1599.0, 18, True, False, "certa")),            # "[18x Sem Juros]" no título
    ("nerdofertas/158077", ("AliExpress", 1672.0, 1672.0, 12, True, False, "possivel")),    # usa moedas
    ("ctofertascelulares/32662", ("?", 1643.2, None, None, None, True, "certa")),           # "CUPOM + PIX" no título
    ("ofertasmundoconectado/41972", ("Magazine Luiza", 1643.2, None, None, None, True, "certa")),        # "pagando no PIX!" embaixo
    ("tecnanofertas/156562", ("Amazon", 1599.0, None, None, None, True, "certa")),          # "Bot de Moedas Ali" é propaganda
    ("achadosdotb/13607", ("Magazine Luiza",)),
])
def test_pagamento_e_loja_em_outra_linha(post, esperado):
    i = _da_postagem(post)[0]
    assert (i.loja, i.pix, i.cartao, i.parcelas, i.sem_juros, i.pix_escrito, g.nivel(i, 2000))[:len(esperado)] == esperado


def test_parcelado_sem_numero_de_vezes():
    txt = "Galaxy A57 128GB\nPor: R$ 1.750,00 via Pix\nPor: R$ {} parcelado{}"
    i = g.itens_do_texto(txt.format("1.890,00", ""), "telegram", "c/1", "u", "")[0]
    assert g.metas(i) == ["parcelado"] and g.nivel(i, 2000) == "possivel" and "parcelado (confira" in g._precos(i)
    i = g.itens_do_texto(txt.format("1.890,00", " sem juros"), "telegram", "c/1", "u", "")[0]
    assert g.nivel(i, 2000) == "certa"
    i = g._de_site("promobit", 1, "Galaxy A57 128GB parcelado sem juros", 1850, "Magalu", "u", "")[0]
    assert g.nivel(i, 2000) == "certa"
    # sem Pix no texto e na faixa do parcelado, "12x sem juros" em outra linha basta
    i = g.itens_do_texto("Galaxy A57 128GB\nR$ 1.850 😱 12X Sem Juros", "telegram", "c/1", "u", "")[0]
    assert g.metas(i) == ["parcelado"] and g.nivel(i, 2000) == "certa"
    i = g.itens_do_texto("Galaxy A57 128GB | CUPOM + PIX\nR$ 1.750", "telegram", "c/1", "u", "")[0]
    assert g.nivel(i, 2000) == ""


@pytest.mark.parametrize("post,fim", [
    ("cacadordesmartphones/5235", ["40iUb8POHq"]),                       # não a página de resgate de cupons
    ("escolhasegura/25104", ["uqOInT"]),                                 # lista: o link da linha do A57
    ("promobyteoficial/162445", ["23meALv"]),                            # a versão de 128 GB, não a de 256 GB
    ("promobyteoficial/163001", ["2UCj6ZK", "1efwByu"]),                 # Watch8 e Watch9, cada um com o seu
    ("xaviertechpromo/440908", ["tag=spy0f-20"]),                        # um link só, mesmo depois de "Resgate cupom"
])
def test_botao_abre_o_produto_certo(post, fim):
    itens = _da_postagem(post)
    assert len(itens) == len(fim) and all(i.link_loja.endswith(f) for i, f in zip(itens, fim))


def test_condicoes_do_preco_aparecem_no_aviso():
    m = lambda p: g.mensagem_alerta(_da_postagem(p)[0], "certa")
    assert "WhatsApp do Magalu" in m("nerdofertas/155783")
    assert "aplicativo da loja" in m("pechinchou/241095")
    assert "aplicativo da loja" not in m("promobyteoficial/162622")      # "Clique e abra com App Magalu" é só o link
    assert "resgatar ou aplicar um cupom" in m("cacadordesmartphones/5235")


def test_dois_cupons_juntos_e_combo_com_buds3():
    assert a57_posts.cupom("use o cupom MAISBLACK + BFMP100") == "MAISBLACK + BFMP100"
    assert a57_posts.cupom("Use os cupons 300PAYDAY e PRESENTE320") == "300PAYDAY + PRESENTE320"
    assert a57_posts.cupom("Use cupom: BLACKAE6 ou IFPWRFJB + 419 moedas") == "BLACKAE6"
    i = g.itens_do_texto("Galaxy A57 5G (128GB) - Azul Escuro + Galaxy Buds3 FE\nR$ 1.690 no Pix", "telegram", "c/1", "u", "")[0]
    assert i.combo == ["Buds3 FE"]


def test_preco_de_outro_celular_nao_e_do_a57():
    t = "Galaxy A37 128GB - R$ 1.299,00 no Pix\nGalaxy A57 {}GB - R$ 1.950,00 no Pix"
    assert [i.pix for i in g.itens_do_texto(t.format(128), "telegram", "c/1", "u", "")] == [1950.0]
    assert g.itens_do_texto(t.format(256), "telegram", "c/1", "u", "") == []
    i = g.itens_do_texto("Galaxy A57 128GB\nR$ 1.650 no Pix\nMelhorias sutis em relação ao A56", "telegram", "c/1", "u", "")[0]
    assert i.pix == 1650.0


def test_nome_da_loja_de_parceiros():
    assert g.loja_canonica("Magazine Você") == "Magazine Luiza"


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
    assert g.avisar([_post(id="g/4", combo=["Fit3"], pix=1601.0)], e, 2000) == 1   # o combo interessa mais
    assert g.avisar([_post(id="g/5", pix=1601.0), _post(id="g/6", combo=["fone"], pix=1601.0)], e, 2000) == 0
    assert g.avisar([_post(id="g/7", combo=["Buds Core"], pix=1601.0)], e, 2000) == 1   # outro acessório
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


def _horas(h: float) -> str:
    return (g.agora() - timedelta(hours=h)).isoformat()


def _aviso(i: g.Item, h: float, niv: str = "certa", visto: float = 0) -> dict:
    e: dict = {}
    g.avisar([i], e, 2000)
    a = e["avisos"][0]
    return dict(a, nivel=niv, quando=_horas(h), visto=_horas(visto or h))


def test_postagem_nao_cala_a_loja_por_dias(telegram):
    e = {"avisos": [_aviso(_post(pix=1554.0, cupom="RELAMPAGO"), 7)]}
    loja = _item(loja="Mercado Livre", vendedor="Loja oficial Samsung", vendedor_id="", pix=1690.0, cartao=1877.0)
    assert g.avisar([loja], e, 2000) == 1                            # a loja oficial entrou na meta
    assert g.avisar([loja], e, 2000) == 0
    e = {"avisos": [_aviso(_post(pix=1690.0), 3)]}
    assert g.avisar([loja], e, 2000) == 0                            # a postagem era deste mesmo preço
    e = {"avisos": [_aviso(_post(pix=1690.0), 13, visto=1)]}
    assert g.avisar([loja], e, 2000) == 1


def test_cupom_novo_no_dia_seguinte_avisa(telegram):
    a = _aviso(_post(cupom="ONTEM10"), 20, visto=3)
    assert g.avisar([_post(cupom="HOJE10", publicado=_horas(1))], {"avisos": [dict(a)]}, 2000) == 1
    assert g.avisar([_post(cupom="ONTEM10", publicado=_horas(1))], {"avisos": [dict(a)]}, 2000) == 0
    assert g.avisar([_post(cupom="OUTRO10", publicado=_horas(9))], {"avisos": [dict(a)]}, 2000) == 0   # mesmo período


def test_loja_nao_identificada_so_cala_o_mesmo_preco(telegram):
    a = _aviso(_post(loja="?", pix=1640.0), 2)
    assert g.avisar([_post(pix=1656.0)], {"avisos": [dict(a)]}, 2000) == 1
    assert g.avisar([_post(pix=1641.0)], {"avisos": [dict(a)]}, 2000) == 0
    assert g.avisar([_item(pix=1640.0, cartao=1833.0)], {"avisos": [dict(a)]}, 2000) == 1     # lido na loja: confirmado
    assert g.avisar([_post(loja="AliExpress", pix=None, cartao=1849.0, parcelas=12, sem_juros=True)],
                    {"avisos": [dict(a)]}, 2000) == 1


def test_vendedor_desconhecido_nao_cala_a_propria_loja(telegram):
    a = _aviso(_item(pix=1660.0, cartao=1844.0, vendedor="Loja Nova", vendedor_id="lojanova"), 1)
    assert g.avisar([_item(pix=1690.0, cartao=1878.0)], {"avisos": [a]}, 2000) == 1


def test_parcelado_bem_melhor_que_o_pix_avisado(telegram):
    a = _aviso(_post(loja="AliExpress", pix=1690.0), 1)
    novo = _post(loja="AliExpress", pix=None, cartao=1450.0, parcelas=12, sem_juros=True)
    assert g.avisar([novo], {"avisos": [dict(a)]}, 2000) == 1
    assert g.avisar([g.Item(**{**g.asdict(novo), "cartao": 1849.0})], {"avisos": [dict(a)]}, 2000) == 0


def test_comparador_nao_cala_ninguem_e_combo_vem_primeiro(telegram):
    a = _aviso(_item(fonte="zoom", tipo="comparador", loja="Amazon", pix=1799.0, cartao=None, parcelas=None, pix_escrito=False,
                     vendedor="", vendedor_id=""), 1, niv="possivel")
    assert g.avisar([_post(loja="Amazon", pix=1799.0, pix_escrito=False)], {"avisos": [a]}, 2000) == 1
    e: dict = {}
    assert g.avisar([_item(pix=1699.0, cartao=1888.0), _item(id="2", pix=1699.0, cartao=1888.0, combo=["Watch9"])], e, 2000) == 1
    assert "Watch9" in telegram[-1][0]


def test_cupom_maior_na_mesma_pagina(telegram):
    pag = dict(pix=1890.0, cartao=2100.0)
    e: dict = {}
    assert g.avisar([_item(cupom="MAGALU200", desconto_cupom=("absolute", 200.0), **pag)], e, 2000) == 1
    assert g.avisar([_item(cupom="MAGALU200", desconto_cupom=["absolute", 200.0], **pag)], e, 2000) == 0
    assert g.avisar([_item(cupom="MAGALU500", desconto_cupom=("absolute", 500.0), **pag)], e, 2000) == 1


def test_referencia_guardada_e_vendedor_sem_comparacao(telegram):
    ruim = _item(pix=1605.0, cartao=1790.0, vendedor="Loja Nova", vendedor_id="lojanova")
    assert g.nivel(ruim, None) == "possivel"                         # nenhuma loja conhecida para comparar
    e: dict = {}
    g.guardar_referencia([_item(pix=1998.9)], e)
    g.guardar_referencia([_item(pix=2069.1)], e)                     # a mais barata não respondeu: a régua não muda
    assert g._referencia([_item(pix=2069.1)], e) == 1998.9
    e["referencia"]["quando"] = _horas(49)
    assert g._referencia([_item(pix=2069.1)], e) == 2069.1


def test_postagem_velha_nao_avisa(telegram):
    velho = (g.agora() - timedelta(hours=g.POST_MAX_H + 1)).isoformat()
    assert g.avisar([_post(publicado=velho), _post(publicado="")], {}, 2000) == 0


def test_falha_no_envio_tenta_de_novo(telegram, monkeypatch):
    e: dict = {}
    monkeypatch.setattr(g.notificar, "enviar", lambda *a, **k: False)
    assert g.avisar([_post()], e, 2000) == 0 and not e.get("avisos")


# ---------- combos (sem meta de preço) ----------

def _combo(pix: float, *nomes: str, **k) -> g.Item:
    return _item(id="-".join(nomes), url="https://x/p/" + "-".join(nomes), pix=pix, cartao=round(pix / 0.9, 2), combo=list(nomes), **k)


def test_combo_sem_meta_avisa_quando_fica_mais_barato(telegram):
    e: dict = {}
    lojas = [_combo(2788.2, "Watch8"), _combo(2968.2, "Watch9")]
    assert g.avisar_combos(lojas, e, 2000) == 0 and not telegram     # a primeira leitura só guarda
    assert g.avisar_combos([_combo(2788.2, "Watch8"), _combo(2950.0, "Watch9")], e, 2000) == 0        # menos de 2%
    promo = _post(id="c/8", pix=2193.0, combo=["Watch9"], cupom="XYZ10")
    assert g.avisar_combos(lojas + [promo], e, 2000) == 1            # a Watch8 mais barata não esconde a queda do Watch9
    texto, silencioso = telegram[-1]
    assert silencioso and "Watch9" in texto and "antes: R$ 2.950,00" not in texto and "antes: R$ 2.968,20" in texto and "XYZ10" in texto and "Watch8" not in texto
    assert g.avisar_combos(lojas + [promo, _post(id="d/1", pix=2190.0, combo=["Watch9"])], e, 2000) == 0
    assert g.avisar_combos(lojas + [_post(id="d/2", pix=2100.0, combo=["Watch9"])], e, 2000) == 1     # caiu mais


def _dia(n: int) -> str:
    return (g.agora() - timedelta(days=n)).date().isoformat()


def test_combo_compara_com_o_menor_preco_da_semana(telegram):
    loja = _combo(2968.2, "Watch9")
    # o menor preço venceu, mas o combo esteve a R$ 2.188 há 3 dias: R$ 2.255 não é novidade
    e = {"combos": {"Watch9": {_dia(8): 2123.0, _dia(3): 2188.0, _dia(1): 2968.2}}}
    assert g.avisar_combos([loja, _post(pix=2255.0, combo=["Watch9"])], e, 2000) == 0
    assert _dia(8) not in e["combos"]["Watch9"]
    assert g.avisar_combos([loja, _post(pix=2100.0, combo=["Watch9"])], e, 2000) == 1
    assert "antes: R$ 2.188,00" in telegram[-1][0]
    # a promoção acabou há mais de uma semana: a volta dela avisa
    e = {"combos": {"Watch9": {_dia(9): 2123.0, _dia(1): 2968.2}}}
    assert g.avisar_combos([loja, _post(pix=2255.0, combo=["Watch9"])], e, 2000) == 1
    # quedas pequenas se somam
    e = {"combos": {"Watch9": {_dia(1): 2968.2}}}
    assert [g.avisar_combos([_combo(p, "Watch9")], e, 2000) for p in (2940.0, 2915.0, 2900.0)] == [0, 0, 1]


def test_preco_errado_de_canal_nao_cala_o_combo(telegram):
    e: dict = {}
    loja = _combo(2968.2, "Watch9")
    g.avisar_combos([loja], e, 2000)
    assert g.avisar_combos([loja, _post(pix=1500.0, combo=["Watch9"])], e, 2000) == 0        # esse sai no 🎯
    assert g.avisar_combos([loja, _post(pix=2213.0, combo=["Watch9"])], e, 2000) == 1


def test_preco_do_relogio_sozinho_nao_e_do_combo():
    for frase in ("Só o Watch9 sai por R$ 1.199", "Watch9 sozinho: R$ 1.199", "O Watch9 está R$ 1.199 na Amazon"):
        itens = g.itens_do_texto(f"A57 5G (128GB) + Watch9 40mm\nR$ 2.193,00 no Pix\n{frase}", "telegram", "c/1", "u", "")
        assert [(i.pix, i.combo) for i in itens] == [(2193.0, ["Watch9"])]


def test_combo_da_loja_visto_pela_primeira_vez_nao_e_oferta(telegram, monkeypatch):
    assert g.avisar_combos([_combo(7918.2, "Watch Ultra2")], {"combos": {}}, 2000) == 0
    # o Magalu falhou na 1ª leitura: a comparação só começa quando ele responder
    fontes = {"Magazine Luiza": (lambda: 1 / 0, 0), "Samsung": (lambda: [_combo(5668.2, "Watch8", loja="Samsung")], 0)}
    monkeypatch.setattr(g, "FONTES", fontes)
    g.rodar()
    fontes["Magazine Luiza"] = (lambda: [_item(), _combo(2788.2, "Watch8")], 0)
    g.rodar()
    assert not any("🎁 <b>Combo do" in t for t, _ in telegram)
    assert list(json.loads(g.ARQ_ESTADO.read_text(encoding="utf-8"))["combos"]["Watch8"].values()) == [2788.2]
    # e parte dos preços de loja já publicados: a promoção que está no ar na estreia avisa
    e = {"ofertas": g.foto([_combo(2788.2, "Watch8")])}
    assert g.avisar_combos([_combo(2788.2, "Watch8"), _post(pix=2100.0, combo=["Watch8"])], e, 2000) == 1


def test_resumo_nao_esconde_nenhum_combo_postado():
    posts = [_post(id=f"c/{n}", pix=2128.0 + 15 * n, combo=["Watch9"], titulo="A57 128GB + Watch9 44mm") for n in range(6)]
    t = g.mensagem_resumo([_item(), *posts, _post(id="c/99", pix=2989.0, combo=["Watch Ultra2"])], {}, [])
    assert "2.989,00" in t and t.count("Watch9 44 mm") == 3
    # o que falta para a meta é do celular, mesmo com um combo mais barato
    t = g.mensagem_resumo([_item(), _combo(1749.0, "Fit3")], {}, [])
    assert "faltam R$ 369,10" in t


def test_combo_novo_e_combo_na_meta(telegram):
    e: dict = {"combos": {}}
    assert g.avisar_combos([_post(pix=3016.0, combo=["Watch Ultra2"])], e, 2000) == 1
    assert g.avisar_combos([_combo(3010.0, "Watch Ultra")], e, 2000) == 0           # o mesmo relógio com outro nome
    assert g.avisar_combos([_post(pix=1643.0, combo=["Fit3"])], e, 2000) == 0       # está na meta do celular: sai no 🎯
    assert e["combos"]["Fit3"] == {_dia(0): 1643.0}
    assert g.avisar_combos([_post(pix=2000.0, combo=["relogio"])], e, 2000) == 0    # sem o modelo não dá para comparar
    assert g.avisar_combos([_combo(2000.0, "Watch8", vendedor="Z", vendedor_id="z")], e, 2000) == 0
    assert g.avisar_combos([_post(pix=1990.0, combo=["Watch8"], condicao=["plano de troca"])], e, 2000) == 0


def test_combo_que_nao_saiu_tenta_de_novo(telegram, monkeypatch):
    e: dict = {}
    g.avisar_combos([_combo(2968.2, "Watch9")], e, 2000)
    ok = g.notificar.enviar
    monkeypatch.setattr(g.notificar, "enviar", lambda *a, **k: False)
    assert g.avisar_combos([_combo(2500.0, "Watch9")], e, 2000) == 0
    monkeypatch.setattr(g.notificar, "enviar", ok)
    assert g.avisar_combos([_combo(2500.0, "Watch9")], e, 2000) == 1


def test_resumo_mostra_combo_de_qualquer_preco():
    t = g.mensagem_resumo([_item(), _combo(5668.2, "Watch8"), _combo(7918.2, "Watch Ultra"),
                           _post(pix=1950.0), _post(id="c/9", pix=3700.0, combo=["Watch9"])], {}, [])
    assert "5.668,20" in t and "7.918,20" in t and "Combos postados" in t and "3.700,00" in t
    assert "faltam R$ 369,10" in t


def test_americanas_procura_os_combos_por_texto(monkeypatch):
    def sku(nome, ean, iid):
        return {"productName": nome, "linkText": "x", "items": [{"itemId": iid, "ean": ean, "sellers": [
            {"sellerId": "1", "sellerName": "AMERICANAS SA", "commertialOffer": {"Price": 2900.0, "AvailableQuantity": 5}}]}]}
    fone = sku("Smartphone Samsung Galaxy A57 128GB", "7892509149495", "1")
    kit = sku("A57 5G (128GB) - Azul Escuro + Galaxy Watch8 40MM BT", "789189718054", "2")
    monkeypatch.setattr(g, "get_json", lambda u: [fone, kit] if "ft=" in u else [fone])
    assert [i.combo for i in g.ler_vtex("Americanas")] == [[]]
    assert [i.combo for i in g.ler_vtex_combos("Americanas")] == [["Watch8"]]
    assert "Americanas (combos)" in g.FONTES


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


def test_resumo_conta_a_promocao_postada_na_meta():
    t = g.mensagem_resumo([_item(), _post(), _post(id="c/2", pix=1690.0, combo=["Watch9"]),
                           _post(id="c/3", pix=2100.0, combo=["Watch8"])], {}, [])
    assert "Teve promoção na meta" in t and "Nas lojas ainda não bateu: faltam R$ 369,10" in t
    assert t.index("1.600,00") < t.index("Watch9") < t.index("Watch8")


def test_resumo_espera_as_lojas(telegram, monkeypatch):
    monkeypatch.setattr(g, "FONTES", {"Magazine Luiza": (lambda: [_item()], 0)})
    g.rodar()
    monkeypatch.setattr(g, "FONTES", {"Magazine Luiza": (lambda: 1 / 0, 0), "Gatry": (lambda: [_post(pix=2500.0)], 0)})
    d = json.loads(g.ARQ_ESTADO.read_text(encoding="utf-8"))
    d["resumo"]["dia"] = "2026-01-01"
    g.ARQ_ESTADO.write_text(json.dumps(d), encoding="utf-8")
    g.ARQ_TEMP.unlink()
    hora = lambda h: monkeypatch.setattr(g, "agora", lambda: datetime(2026, 12, 31, h, 5, tzinfo=timezone(timedelta(hours=-3))))
    hora(9)
    g.rodar()
    assert len(telegram) == 1                                        # nenhuma loja: espera
    hora(10)
    g.rodar()
    assert len(telegram) == 2 and "última leitura" in telegram[1][0] and "2.069,10" in telegram[1][0]
    assert json.loads(g.ARQ_ESTADO.read_text(encoding="utf-8"))["ofertas"]      # os preços conhecidos não se perdem


def test_queda_que_nao_saiu_tenta_de_novo(telegram, monkeypatch):
    preco = [2069.1]
    monkeypatch.setattr(g, "FONTES", {"Magazine Luiza": (lambda: [_item(pix=preco[0])], 0)})
    g.rodar()
    ok = g.notificar.enviar
    monkeypatch.setattr(g.notificar, "enviar", lambda *a, **k: False)
    preco[0] = 1799.0
    g.rodar()
    monkeypatch.setattr(g.notificar, "enviar", ok)
    g.rodar(), g.rodar()
    assert ["menor preço caiu" in t for t, _ in telegram] == [False, True]


def test_estado_quebrado_volta_ao_ultimo_commit(tmp_path, monkeypatch):
    arq = tmp_path / "docs" / "galaxy_a57.json"
    arq.parent.mkdir()
    monkeypatch.setattr(g, "ARQ_ESTADO", arq)
    assert g._ler_estado() == {}                                     # ainda não existe
    arq.write_text('{"inicio": "30/12"}', encoding="utf-8")
    git = lambda *a: subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a], cwd=tmp_path, check=True,
                                    capture_output=True)
    git("init", "-q"), git("add", "."), git("commit", "-q", "-m", "x")
    arq.write_text("<<<<<<< HEAD\n{", encoding="utf-8")
    assert g._ler_estado() == {"inicio": "30/12"}


def test_resumo_avulso_nao_mexe_no_estado(telegram, monkeypatch):
    monkeypatch.setattr(g, "FONTES", {"Magazine Luiza": (lambda: [_item(pix=1650.0)], 0)})
    assert g.so_resumo() == 0
    assert len(telegram) == 1 and "resumo de" in telegram[0][0] and not g.ARQ_ESTADO.exists()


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
    assert set(json.loads(g.ARQ_ESTADO.read_text(encoding="utf-8"))) <= {
        "avisos", "combos", "inicio", "minimo", "ofertas", "referencia", "resumo"}
