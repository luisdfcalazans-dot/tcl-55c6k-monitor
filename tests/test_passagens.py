"""Monitor de passagens (02/12/2026): leitura dos aria-labels do Google Flights, ordem, noite e regra de envio;
"desça na escala" (03/12/2026)."""

import base64
import json

from monitor import passagens as p


def _label(preco, cia, saida, chegada, de="Aeroporto Internacional de Brasília - Presidente Juscelino Kubitschek",
           para="Aeroporto de São Paulo/Congonhas–Deputado Freitas Nobre", tipo="Voo direto da"):
    return (f'<li aria-label="A partir de {preco} Reais brasileiros. {tipo} {cia}. Sai do aeroporto {de} às {saida} '
            f'do dia sexta-feira, dezembro 18 e chega no aeroporto {para} às {chegada} do dia sexta-feira, '
            f'dezembro 18. Duração total: 1 h 40 min.   Selecionar voo"></li>')


PAGINA = "".join([
    _label(1381, "LATAM", "18:40", "20:25"),
    _label(995, "LATAM", "20:45", "22:25", para="Aeroporto Internacional de Viracopos"),
    _label(941, "Gol", "09:05", "10:45", para="Aeroporto Internacional de Viracopos"),
    _label(995, "LATAM", "20:45", "22:25", para="Aeroporto Internacional de Viracopos"),   # repetido
    _label("1.598", "Gol", "20:35", "22:20"),
    _label(1200, "LATAM", "19:00", "23:30", tipo="Voo com 1 parada da"),
])


def test_extrai_ordena_e_tira_repetidos():
    voos = p.extrair_voos(PAGINA)
    assert [v.preco for v in voos] == [941, 995, 1200, 1381, 1598]
    assert voos[0].cia == "GOL" and voos[0].para == "VCP" and voos[0].de == "BSB" and not voos[0].noite
    assert voos[1].noite and voos[1].saida == "20:45"
    assert voos[2].paradas == 1
    assert voos[3].para == "CGH"


DADOS = (',[[["G3",["Gol"],[[null,null,null,"BSB","Brasília","Viracopos","VCP",null,[9,5],null,[10,45],100,'
         '[2026,12,18],[2026,12,18],["G3","1724",null,"Gol"]]]],'
         '[[["LA",["LATAM"],[[null,null,"Latam Airlines Brasil","BSB","Brasília","Viracopos","VCP",null,[20,45],null,'
         '[22,25],100,[2026,12,18],[2026,12,18],["LA","3384",null,"LATAM"]]]],'
         '[[["AD",["Azul"],[[null,null,null,"BSB","Brasília","Viracopos","VCP",null,[23,15],1,[null,50],95,'
         '[2026,12,18],[2026,12,19],["AD","6595",null,"Azul"]]]]')


def test_numero_do_voo_e_link_de_compra():
    pagina = PAGINA + _label(1100, "Azul", "23:15", "00:50", para="Aeroporto Internacional de Viracopos") + DADOS
    voos = {(v.cia, v.saida): v for v in p.extrair_voos(pagina, "2026-12-18")}
    assert voos[("GOL", "09:05")].numero == "G3 1724"
    assert voos[("LATAM", "20:45")].numero == "LA 3384"
    assert voos[("Azul", "23:15")].numero == "AD 6595"      # chega no dia seguinte, à 00:50
    assert voos[("LATAM", "19:00")].numero == ""           # com escala: sem link direto
    # o mesmo tfs que o Google gera ao clicar no voo G3 1724 (só troca a cidade pelo aeroporto)
    assert p.url_compra(voos[("GOL", "09:05")]) == (
        "https://www.google.com/travel/flights/booking?tfs=CBwQAhpAEgoyMDI2LTEyLTE4IiAKA0JTQhIKMjAyNi0xMi0xOBoD"
        "VkNQKgJHMzIEMTcyNGoHCAESA0JTQnIHCAESA1ZDUEABSAFwAYIBCwj___________8BmAEC&hl=pt-BR&gl=BR&curr=BRL")
    assert "/travel/flights?q=" in p.url_compra(voos[("LATAM", "19:00")])


def test_mensagem_lista_noite_do_mais_barato_ao_mais_caro():
    ida = p.extrair_voos(PAGINA + DADOS, "2026-12-18")
    msgs = p.montar_mensagens(ida, ida, {})
    assert len(msgs) == 3 and all(len(m) <= 4000 for m in msgs)
    texto = msgs[1]
    assert texto.count("🛒 comprar") >= 4 and "booking?tfs=" in texto
    pos = [texto.index(x) for x in ("R$ 995</b> · LATAM · 20:45", "R$ 1.200", "R$ 1.381", "R$ 1.598")]
    assert pos == sorted(pos)
    assert "Mais barata do dia, qualquer horário: R$ 941" in texto
    assert "Ida + volta à noite" in msgs[0] and "R$ 1.990" in msgs[0] and "🛒ida" in msgs[0]


def test_so_avisa_mudanca_confirmada(tmp_path, monkeypatch):
    monkeypatch.setattr(p, "ARQ_ESTADO", tmp_path / "passagens.json")
    monkeypatch.setattr(p, "ARQ_TEMP", tmp_path / "tmp.json")
    monkeypatch.setattr(p.time, "sleep", lambda s: None)
    enviados = []
    monkeypatch.setattr(p.notificar, "enviar", lambda t, silencioso=False: enviados.append(t) or True)
    paginas = {"ida": PAGINA, "volta": PAGINA}
    monkeypatch.setattr(p, "buscar", lambda o, d, data: p.extrair_voos(paginas["ida" if o == p.ORIGEM else "volta"]))
    monkeypatch.setattr(p, "buscar_escala", lambda chave: [])

    assert p.rodar() == 0 and len(enviados) == 3          # primeira leitura: manda a lista (3 mensagens)
    assert p.rodar() == 0 and len(enviados) == 3          # sem mudança: nada
    paginas["ida"] = PAGINA.replace("A partir de 995", "A partir de 899")
    assert p.rodar() == 0 and len(enviados) == 3          # mudou: espera confirmar
    assert p.rodar() == 0 and len(enviados) == 6          # confirmou: manda
    assert "🔻era R$ 995" in enviados[4]


# ---------- "desça na escala" (03/12/2026) ----------

def _seg(de, para, saida, chegada, cia, num, data=(2026, 12, 18)):
    s = [None] * 23          # nos dados ds:1: [3] de, [6] para, [8] saída, [10] chegada, [20] data, [22] voo
    s[3], s[6], s[8], s[10], s[20], s[22] = de, para, saida, chegada, list(data), [cia, num, None, "x"]
    return s


def _it(cia, nome, segs, preco):
    return [[cia, [nome], segs], [[None, preco]]]


def _pagina_ds1(principais, demais=()):
    dados = [None, None, [list(principais)], [list(demais)]]
    return ("<script>AF_initDataCallback({key: 'ds:1', hash: '7', data:" + json.dumps(dados, separators=(",", ":"))
            + ", sideChannel: {}});</script>")


IDA_CWB = _pagina_ds1([
    _it("AD", "Azul", [_seg("BSB", "VCP", [19, 20], [21, 5], "AD", "4525"),
                       _seg("VCP", "CWB", [22], [23, 10], "AD", "2865")], 1232),
    _it("AD", "Azul", [_seg("BSB", "VCP", [19, 20], [21, 5], "AD", "4525"),
                       _seg("VCP", "POA", [22, 30], [None, 10], "AD", "4100")], 1500),   # mesmo voo, mais caro
    _it("G3", "Gol", [_seg("BSB", "GIG", [18, 5], [19, 50], "G3", "1500"),
                      _seg("GIG", "CWB", [20, 40], [22, 20], "G3", "1501")], 700),       # 1º pouso fora de SP
], [
    _it("LA", "LATAM", [_seg("BSB", "CWB", [21], [23, 5], "LA", "3001")], 650),          # direto até lá: não serve
])

VOLTA_PMW = _pagina_ds1([
    _it("LA", "LATAM", [_seg("GRU", "BSB", [23, 40], [None, 55], "LA", "4535", (2026, 12, 20)),
                        _seg("BSB", "PMW", [8, 10], [9, 30], "LA", "4700", (2026, 12, 21))], 931),
    _it("LA", "LATAM", [_seg("GRU", "PMW", [20], [22, 40], "LA", "4800", (2026, 12, 20))], 800),
])


def test_desca_na_escala_le_o_bilhete_e_fica_com_o_1o_trecho():
    its = p.extrair_itinerarios(IDA_CWB)
    assert len(its) == 4 and its[0].trechos[1]["saida"] == "22:00"            # hora cheia: [22]
    assert its[1].trechos[1]["chegada"] == "00:10"                            # meia-noite: [null,10]
    ida = p.desca_na_escala(its, volta=False)
    assert [(v.preco, v.bilhete_ate) for v in ida] == [(1232, "CWB"), (1500, "POA")]
    v = ida[0]
    assert (v.cia, v.saida, v.chegada, v.de, v.para, v.paradas, v.numero) == \
        ("Azul", "19:20", "21:05", "BSB", "VCP", 0, "AD 4525")
    volta = p.desca_na_escala(p.extrair_itinerarios(VOLTA_PMW), volta=True)
    assert [(v.cia, v.saida, v.de, v.para, v.bilhete_ate, v.preco) for v in volta] == \
        [("LATAM", "23:40", "GRU", "BSB", "PMW", 931)]
    assert p.extrair_itinerarios("<html>sem dados</html>") == []


def test_juntar_fica_com_o_jeito_mais_barato_de_comprar_cada_voo():
    direto = p.Voo(preco=1822, cia="Azul", saida="19:20", chegada="21:05", de="BSB", para="VCP", paradas=0,
                   duracao="", data="2026-12-18", numero="AD 4525")
    outro = p.Voo(preco=995, cia="LATAM", saida="20:45", chegada="22:25", de="BSB", para="VCP", paradas=0, duracao="")
    lista = p.juntar([direto, outro], p.desca_na_escala(p.extrair_itinerarios(IDA_CWB), volta=False))
    assert [(v.cia, v.preco, v.bilhete_ate, v.preco_direto) for v in lista] == \
        [("LATAM", 995, "", None), ("Azul", 1232, "CWB", 1822)]
    # o link compra o bilhete inteiro (os 2 trechos, até Curitiba)
    url = p.url_compra(lista[1])
    tfs = url.split("tfs=")[1].split("&")[0]
    pb = base64.urlsafe_b64decode(tfs + "=" * (-len(tfs) % 4))
    assert b"4525" in pb and b"2865" in pb and b"CWB" in pb and b"POA" not in pb
    # bilhete com escala mais caro que o direto não substitui o direto
    caro = p.juntar([p.Voo(preco=900, cia="Azul", saida="19:20", chegada="21:05", de="BSB", para="VCP",
                           paradas=0, duracao="")], p.desca_na_escala(p.extrair_itinerarios(IDA_CWB), volta=False))
    assert [(v.preco, v.bilhete_ate) for v in caro] == [(900, "")]


def test_mensagem_marca_o_desca_na_escala():
    ida = p.juntar(p.extrair_voos(PAGINA + DADOS, "2026-12-18"),
                   p.desca_na_escala(p.extrair_itinerarios(IDA_CWB), volta=False))
    volta = p.juntar(p.extrair_voos(PAGINA, "2026-12-20"),
                     p.desca_na_escala(p.extrair_itinerarios(VOLTA_PMW), volta=True))
    msgs = p.montar_mensagens(ida, volta, {})
    assert len(msgs) == 3 and all(len(m) <= 4000 for m in msgs)
    assert "🔀 bilhete até Curitiba, desça em VCP" in msgs[1]
    assert "🔀 bilhete até Palmas, desça em BSB" in msgs[2]
    assert "(GRU)🔀" in msgs[0] and "sem mala despachada" in msgs[0]
    # sem nenhum bilhete com escala, a explicação não aparece
    assert "🔀" not in p.montar_mensagens(p.extrair_voos(PAGINA), p.extrair_voos(PAGINA), {})[0]


def test_rodizio_das_cidades(tmp_path, monkeypatch):
    monkeypatch.setattr(p.time, "sleep", lambda s: None)
    monkeypatch.setattr(p, "ESCALA_IDA", ["CWB", "POA", "FLN"])
    monkeypatch.setattr(p, "ESCALA_VOLTA", ["PMW", "GYN"])
    monkeypatch.setattr(p, "ESCALA_POR_RODADA", 2)
    monkeypatch.setattr(p, "SKIPLAGGED", False)
    lidas, falhar = [], set()

    def falsa(chave):
        lidas.append(chave)
        if chave in falhar:
            raise RuntimeError(chave + ": HTTP 429")
        modo, cidade = chave.split("|")
        pag = IDA_CWB if cidade == "CWB" else VOLTA_PMW if cidade == "PMW" else _pagina_ds1([])
        return p.desca_na_escala(p.extrair_itinerarios(pag), volta=(modo == "volta"))

    monkeypatch.setattr(p, "buscar_escala", falsa)
    tmp = {}
    ida, volta = p.atualizar_escalas(tmp)
    assert len(lidas) == 5                                   # 1ª leitura: todas as cidades
    assert [v.preco for v in ida] == [1232, 1500] and [v.preco for v in volta] == [931]
    lidas.clear()
    falhar.update({"ida|CWB", "ida|POA", "ida|FLN", "volta|PMW", "volta|GYN"})
    ida, volta = p.atualizar_escalas(json.loads(json.dumps(tmp)))   # o cache sobrevive ao json
    assert len(lidas) == 2                                   # depois: só as mais antigas
    assert [v.preco for v in ida] == [1232, 1500]            # falhou: fica o dado anterior
    tmp["escala"]["ida|CWB"]["t"] -= 4 * 3600               # dado velho (mais de 3 h) sai da lista
    ida, volta = p.atualizar_escalas(tmp)
    assert ida == [] and [v.preco for v in volta] == [931]


# ---------- Skiplagged (03/12/2026) ----------

def _sks(cia, num, de, saida, para, chegada):
    return {"airline": cia, "flight_number": num, "departure": {"time": saida + ":00-03:00", "airport": de},
            "arrival": {"time": chegada + ":00-03:00", "airport": para}}


SK = {
    "cities": {"SDU": {"name": "Rio de Janeiro", "display_city": "Rio de Janeiro"}},
    "flights": {
        "a": {"segments": [_sks("G3", 1419, "BSB", "2026-12-18T20:35", "CGH", "2026-12-18T22:20"),
                           _sks("G3", 1420, "CGH", "2026-12-18T23:00", "SDU", "2026-12-19T00:05")]},
        "b": {"segments": [_sks("G3", 1419, "BSB", "2026-12-18T20:35", "CGH", "2026-12-18T22:20")]},
        "c": {"segments": [_sks("LA", 3001, "BSB", "2026-12-18T09:00", "CGH", "2026-12-18T10:40")]},
        "d": {"segments": [_sks("G3", 1500, "BSB", "2026-12-18T21:00", "MAO", "2026-12-18T23:50"),   # 1º pouso
                           _sks("G3", 1501, "MAO", "2026-12-19T01:00", "GRU", "2026-12-19T05:00"),   # fora de SP
                           _sks("G3", 1502, "GRU", "2026-12-19T06:00", "CNF", "2026-12-19T07:10")]},
    },
    "itineraries": {"outbound": [{"flight": "a", "one_way_price": 25000}, {"flight": "b", "one_way_price": 28000},
                                 {"flight": "c", "one_way_price": 20000}, {"flight": "d", "one_way_price": 9000},
                                 {"flight": "sumiu", "one_way_price": 1}]},
}

GOOGLE_IDA = [
    p.Voo(preco=1579, cia="GOL", saida="20:35", chegada="22:20", de="BSB", para="CGH", paradas=0, duracao="",
          data="2026-12-18", numero="G3 1419"),
    p.Voo(preco=1130, cia="LATAM", saida="09:00", chegada="10:40", de="BSB", para="CGH", paradas=0, duracao="",
          data="2026-12-18", numero="LA 3001"),
]


class _Resp:
    status_code = 200

    def __init__(self, dados):
        self.dados = dados

    def json(self):
        return self.dados


def test_skiplagged_acha_bilhete_converte_e_junta(monkeypatch):
    urls = []
    monkeypatch.setattr(p.requests, "get", lambda url, **kw: urls.append(url) or _Resp(SK))
    sk = p.buscar_escala("sk|ida|CGH")
    assert "from=BSB&to=CGH&depart=2026-12-18" in urls[0]
    escondidos = [v for v in sk if v.bilhete_ate]
    assert [(v.cia, v.saida, v.de, v.para, v.bilhete_ate, v.bilhete_nome, v.preco_usd) for v in escondidos] ==         [("GOL", "20:35", "BSB", "CGH", "SDU", "Rio de Janeiro", 25000)]       # o que pousa 1º em Manaus fica de fora
    taxa = p.taxa_dolar(GOOGLE_IDA, sk)
    assert taxa == 5.645                                                  # mediana de 1579/280 e 1130/200
    reais = p.em_reais(sk, taxa)
    assert [(v.preco, v.bilhete_ate) for v in reais] == [(1411, "SDU")]   # os diretos só servem para a taxa
    assert p.em_reais(sk, None) == []                                     # sem taxa, nada do Skiplagged entra
    lista = p.juntar(GOOGLE_IDA, reais)
    v = next(x for x in lista if x.saida == "20:35")
    assert (v.preco, v.preco_direto, v.bilhete_ate) == (1411, 1579, "SDU")
    linha = p._linha_voo(1, v, {})
    assert "🔀 bilhete até Rio de Janeiro, desça em CGH (direto R$ 1.579) · ≈ Skiplagged US$ 250" in linha
    assert "booking?tfs=" in linha
    msgs = p.montar_mensagens(lista, lista, {})
    assert "≈ = achado no Skiplagged" in msgs[1]
    # resposta de erro do site vira RuntimeError (o rodízio guarda o dado anterior)
    monkeypatch.setattr(p.requests, "get", lambda url, **kw: _Resp({"success": False, "message": "Invalid value"}))
    try:
        p.buscar_escala("sk|volta|GRU")
        raise AssertionError("devia falhar")
    except RuntimeError as e:
        assert "sk|volta|GRU" in str(e)


def test_taxa_nao_oscila_a_toa(tmp_path, monkeypatch):
    monkeypatch.setattr(p, "ARQ_ESTADO", tmp_path / "passagens.json")
    monkeypatch.setattr(p, "ARQ_TEMP", tmp_path / "tmp.json")
    monkeypatch.setattr(p.time, "sleep", lambda s: None)
    monkeypatch.setattr(p.notificar, "enviar", lambda t, silencioso=False: True)
    monkeypatch.setattr(p, "buscar", lambda o, d, data: list(GOOGLE_IDA))
    taxas = iter([5.645, 5.66, 5.80])
    monkeypatch.setattr(p, "atualizar_escalas", lambda tmp: ([], []))
    monkeypatch.setattr(p, "taxa_dolar", lambda g, s: next(taxas))
    vistas = []
    for _ in range(3):
        p.rodar()
        vistas.append(p._ler(p.ARQ_TEMP)["taxa"])
    assert vistas == [5.645, 5.645, 5.80]          # 5,66 é menos de 1% de diferença: fica a anterior
