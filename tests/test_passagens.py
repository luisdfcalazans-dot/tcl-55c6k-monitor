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
    assert p.extrair_itinerarios("<html>sem dados</html>") is None          # sem o bloco: falha, não "nenhum voo"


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
    monkeypatch.setattr(p, "KIWI", False)
    monkeypatch.setattr(p, "PASSAGENSPROMO", False)
    monkeypatch.setattr(p, "VAIDEPROMO", [])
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
    # teto de tempo: sem tempo, nenhuma busca nova (o que está no cache continua valendo)
    lidas.clear()
    del tmp["escala"]["volta|GYN"]
    ida, volta = p.atualizar_escalas(tmp, orcamento_s=-1)
    assert lidas == [] and [v.preco for v in volta] == [931]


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
    monkeypatch.setattr(p, "MIN_PARES_TAXA", 2)
    urls = []
    monkeypatch.setattr(p.requests, "get", lambda url, **kw: urls.append(url) or _Resp(SK))
    sk = p.buscar_escala("sk|ida|CGH")
    assert "from=BSB&to=CGH&depart=2026-12-18" in urls[0]
    escondidos = [v for v in sk if v.bilhete_ate]
    assert [(v.cia, v.saida, v.de, v.para, v.bilhete_ate, v.bilhete_nome, v.preco_usd) for v in escondidos] ==         [("GOL", "20:35", "BSB", "CGH", "SDU", "Rio de Janeiro", 25000)]       # o que pousa 1º em Manaus fica de fora
    taxa = p.taxa_dolar(GOOGLE_IDA, sk)
    assert taxa == 5.645                                                  # mediana de 1579/280 e 1130/200
    monkeypatch.setattr(p, "MIN_PARES_TAXA", 3)
    assert p.taxa_dolar(GOOGLE_IDA, sk) is None                           # poucos voos em comum: não confia
    monkeypatch.setattr(p, "MIN_PARES_TAXA", 2)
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
    taxas = iter([5.645, 5.66, 5.80, 5.81])
    monkeypatch.setattr(p, "atualizar_escalas", lambda tmp: ([], []))
    monkeypatch.setattr(p, "taxa_dolar", lambda g, s: next(taxas))
    vistas = []
    for _ in range(4):
        p.rodar()
        vistas.append(p._ler(p.ARQ_ESTADO)["taxa_dolar"]["valor"])
    # 5,66 é menos de 1% de diferença: fica a anterior; 5,80 só vale quando se repete (5,81) na leitura seguinte
    assert vistas == [5.645, 5.645, 5.645, 5.81]


# ---------- Kiwi.com (03/12/2026) ----------

def _kw(preco, cia, num, de, saida, para, chegada, oculto=None, url="/br/booking/?token=abc", mais=()):
    segs = [{"segment": {"source": {"localTime": saida + ":00", "station": {"code": de}},
                         "destination": {"localTime": chegada + ":00", "station": {"code": para}},
                         "code": num, "carrier": {"code": cia, "name": cia}, "hiddenDestination": oculto}}]
    segs += [{"segment": s} for s in mais]
    return {"__typename": "ItineraryOneWay", "price": {"amount": str(preco)},
            "travelHack": {"isTrueHiddenCity": bool(oculto), "isThrowawayTicket": False},
            "bookingOptions": {"edges": [{"node": {"bookingUrl": url, "price": {"amount": str(preco)}}}]},
            "sector": {"sectorSegments": segs}}


KW = {"data": {"onewayItineraries": {"__typename": "Itineraries", "itineraries": [
    _kw("799.6", "LA", "3384", "BSB", "2026-12-18T20:45", "VCP", "2026-12-18T22:25"),
    _kw(1500, "G3", "1459", "BSB", "2026-12-18T21:35", "GRU", "2026-12-18T23:10",
        oculto={"code": "AJU", "city": {"name": "Aracaju"}}, url=""),
    _kw(900, "G3", "1902", "BSB", "2026-12-18T23:10", "SSA", "2026-12-19T01:10",            # escala no meio:
        mais=[{"source": {"localTime": "2026-12-19T02:00:00", "station": {"code": "SSA"}},   # não serve
               "destination": {"localTime": "2026-12-19T04:30:00", "station": {"code": "GRU"}},
               "code": "1903", "carrier": {"code": "G3", "name": "G3"}, "hiddenDestination": None}]),
]}}}


def test_kiwi_le_compara_com_o_google_e_mostra(monkeypatch):
    enviados = []
    monkeypatch.setattr(p.requests, "post", lambda url, **kw: enviados.append(kw["json"]["variables"]) or _Resp(KW))
    kiwi = p.buscar_escala("kw|ida|VCP")
    it = enviados[0]["search"]["itinerary"]
    assert it["source"]["ids"] == ["Station:airport:BSB"] and it["destination"]["ids"] == ["Station:airport:VCP"]
    assert enviados[0]["options"]["currency"] == "brl"
    assert [(v.cia, v.saida, v.de, v.para, v.preco, v.numero, v.bilhete_ate, v.fonte) for v in kiwi] == [
        ("LATAM", "20:45", "BSB", "VCP", 800, "LA 3384", "", "kiwi"),
        ("GOL", "21:35", "BSB", "GRU", 1500, "G3 1459", "AJU", "kiwi")]
    assert kiwi[0].link == "https://www.kiwi.com/br/booking/?token=abc"
    assert kiwi[1].link == ("https://www.kiwi.com/br/search/results/brasilia-distrito-federal-brasil/"
                           "sao-paulo-sao-paulo-brasil/2026-12-18/no-return")   # sem link de compra
    google = [p.Voo(preco=851, cia="LATAM", saida="20:45", chegada="22:25", de="BSB", para="VCP", paradas=0,
                    duracao="", data="2026-12-18", numero="LA 3384"),
              p.Voo(preco=2301, cia="GOL", saida="21:35", chegada="23:10", de="BSB", para="GRU", paradas=0,
                    duracao="", data="2026-12-18", numero="G3 1459")]
    lista = p.juntar(google, p.em_reais(kiwi, None))       # o Kiwi não depende da taxa do dólar
    a, b = lista
    assert (a.preco, a.fonte, a.preco_direto) == (800, "kiwi", 851)
    assert "🥝 Kiwi.com (Google R$ 851)" in p._linha_voo(1, a, {}) and "kiwi.com/br/booking" in p._linha_voo(1, a, {})
    assert "🔀 bilhete até Aracaju, desça em GRU (direto R$ 2.301) · 🥝 Kiwi.com" in p._linha_voo(2, b, {})
    msgs = p.montar_mensagens(lista, lista, {})
    assert "🥝 = mais barato na Kiwi.com" in msgs[1] and "(VCP*)🥝" in msgs[0]
    # mais caro que o Google: fica o do Google
    caro = p.juntar([p.replace(google[0], preco=700)], p.em_reais(kiwi[:1], None))
    assert [(v.preco, v.fonte) for v in caro] == [(700, "")]
    # erro do site vira RuntimeError (o rodízio guarda o dado anterior)
    monkeypatch.setattr(p.requests, "post", lambda url, **kw: _Resp(
        {"data": {"onewayItineraries": {"__typename": "AppError", "error": "bad input"}}}))
    try:
        p.buscar_escala("kw|volta|GRU")
        raise AssertionError("devia falhar")
    except RuntimeError as e:
        assert "kw|volta|GRU" in str(e) and "bad input" in str(e)


# ---------- revisão wf_69c36c09-89e (03/12/2026) ----------

def _voo(preco, cia="LATAM", saida="20:45", de="BSB", para="VCP", **kw):
    return p.Voo(preco=preco, cia=cia, saida=saida, chegada="22:25", de=de, para=para, paradas=0, duracao="",
                 data="2026-12-18", **kw)


def test_kiwi_com_link_longo_nao_estoura_a_mensagem():
    longo = "https://www.kiwi.com/br/booking/?token=" + "x" * 1300
    ida = [_voo(700 + i, saida=f"{18 + i // 2}:{(i % 2) * 30:02d}", numero=f"LA {3000 + i}", fonte="kiwi", link=longo)
           for i in range(8)] + [_voo(600, saida="09:00", fonte="kiwi", link=longo)]
    ida.sort(key=lambda v: (v.preco, v.saida))             # como sai de juntar()
    msgs = p.montar_mensagens(ida, ida, {})
    assert all(len(m) <= 4000 for m in msgs)
    assert "1. <b>R$ 1.400</b>" in msgs[0] and "token=" not in msgs[0]     # combinações com o link curto
    for m in msgs[1:]:
        assert m.count("<a ") == m.count("</a>")                            # nenhum link cortado no meio
        mostrados = m.count("token=")
        assert 1 <= mostrados < 8 and f"… e mais {8 - mostrados} voos mais caros" in m
        assert "🥝 = mais barato na Kiwi.com" in m and "Mais barata do dia" in m


def test_kiwi_item_malformado_e_pulado():
    ruim = {"__typename": "ItineraryOneWay", "price": {"amount": "x"}, "sector": None}
    sem_hora = _kw(500, "LA", "1", "BSB", "2026-12-18T20:00", "GRU", "2026-12-18T21:40")
    sem_hora["sector"]["sectorSegments"][0]["segment"]["source"]["localTime"] = None
    sem_node = _kw(800, "AD", "2", "BSB", "2026-12-18T19:00", "VCP", "2026-12-18T20:40")
    sem_node["bookingOptions"]["edges"] = [None]
    d = {"data": {"onewayItineraries": {"__typename": "Itineraries", "itineraries": [ruim, sem_hora, sem_node, None]}}}
    vs = p.extrair_kiwi(d)
    assert [(v.preco, v.cia) for v in vs] == [(800, "Azul")] and "kiwi.com/br/search/results" in vs[0].link


def test_pagina_sem_dados_nao_apaga_o_cache(monkeypatch):
    class R:
        status_code, url, content = 200, "https://www.google.com/travel/flights", b"<html>consentimento</html>"
    monkeypatch.setattr(p.requests, "get", lambda *a, **kw: R())
    try:
        p.buscar_escala("ida|CWB")
        raise AssertionError("devia falhar")
    except RuntimeError as e:
        assert "sem os dados" in str(e)


def test_busca_que_sempre_falha_nao_trava_o_rodizio(monkeypatch):
    monkeypatch.setattr(p.time, "sleep", lambda s: None)
    monkeypatch.setattr(p, "ESCALA_IDA", ["CWB", "POA", "FLN", "UDI"])
    monkeypatch.setattr(p, "ESCALA_VOLTA", [])
    monkeypatch.setattr(p, "SKIPLAGGED", False)
    monkeypatch.setattr(p, "KIWI", False)
    monkeypatch.setattr(p, "PASSAGENSPROMO", False)
    monkeypatch.setattr(p, "VAIDEPROMO", [])
    monkeypatch.setattr(p, "ESCALA_POR_RODADA", 2)
    lidas = []
    relogio = iter(range(1000, 2000))
    monkeypatch.setattr(p.time, "time", lambda: next(relogio))

    def falsa(chave):
        lidas.append(chave)
        if chave == "ida|CWB":
            raise ValueError("resposta estranha")        # qualquer exceção, não só RuntimeError
        return []
    monkeypatch.setattr(p, "buscar_escala", falsa)
    tmp = {}
    p.atualizar_escalas(tmp)                                # 1ª: todas
    for _ in range(3):
        p.atualizar_escalas(tmp)
    # depois da 1ª, cada leitura relê as 2 de tentativa mais antiga: todas as cidades continuam sendo relidas
    assert {k for k in lidas[4:]} == {"ida|CWB", "ida|POA", "ida|FLN", "ida|UDI"}
    assert tmp["escala"]["ida|CWB"]["t"] == 0               # sem dado: vencido, não entra na lista


def test_confirmacao_por_voo_e_taxa_nao_gera_aviso(tmp_path, monkeypatch):
    monkeypatch.setattr(p, "ARQ_ESTADO", tmp_path / "passagens.json")
    monkeypatch.setattr(p, "ARQ_TEMP", tmp_path / "tmp.json")
    monkeypatch.setattr(p.time, "sleep", lambda s: None)
    enviados = []
    monkeypatch.setattr(p.notificar, "enviar", lambda t, silencioso=False: enviados.append(t) or True)
    precos = {"gol": 1139, "oscila": 1500}
    leitura = {"n": 0}

    def google(o, d, data):
        vs = [_voo(precos["gol"], cia="GOL", saida="19:25", para="CGH", numero="G3 1417"),
              _voo(1700, cia="Azul", saida="19:20", numero="AD 4525")]
        if o == p.ORIGEM and leitura["n"] % 2:              # um voo que entra e sai da busca a cada leitura
            vs.append(_voo(precos["oscila"], cia="LATAM", saida="22:00", para="GRU"))
        return vs
    monkeypatch.setattr(p, "buscar", google)
    sk = _voo(0, cia="Azul", saida="19:20", bilhete_ate="CWB", preco_usd=25000)
    monkeypatch.setattr(p, "atualizar_escalas", lambda tmp: ([sk], []))
    taxas = iter([5.6, 5.6] + [6.2] * 20)                  # a taxa estimada muda (e se confirma) sozinha
    monkeypatch.setattr(p, "taxa_dolar", lambda g, s: next(taxas))

    def ler():
        p.rodar()
        leitura["n"] += 1
    ler()
    assert len(enviados) == 3                               # 1ª leitura: lista
    ler(); ler(); ler()
    assert len(enviados) == 3                               # taxa mudou (US$ 250 fixo) e voo oscilando: sem aviso
    precos["gol"] = 1053                                    # queda real, enquanto o outro voo continua oscilando
    ler()
    assert len(enviados) == 3                               # espera confirmar
    ler()
    assert len(enviados) == 6 and "🔻era R$ 1.139" in enviados[4]
    assert p._ler(p.ARQ_ESTADO)["minimo"]["ida"]["preco"] == 1053   # o ≈ do Skiplagged não vira recorde


# ---------- Vai de Promo (06/12/2026) ----------

def _vps(cod, num, de, saida, para, chegada):
    return {"marketing_carrier_code": cod, "flight_number": num, "departure": {"location": de, "date": saida + ":00"},
            "arrival": {"location": para, "date": chegada + ":00"}}


def _vpit(*segs):
    return {"journeys": [{"segments": list(segs)}]}


def _vppr(total, pix):
    return {"total": total, "service": {"discounts": {"pix": pix}}}


VP_IDA = {
    "errors": [],
    "itineraries": [[
        _vpit(_vps("G3", "1417", "BSB", "2026-12-18T19:25", "CGH", "2026-12-18T21:15")),        # 0
        _vpit(_vps("G3", "1419", "BSB", "2026-12-18T20:35", "CGH", "2026-12-18T22:20")),        # 1
        _vpit(_vps("G3", "1500", "BSB", "2026-12-18T19:00", "SJK", "2026-12-18T20:40")),        # 2 fora de SP
        _vpit(_vps("G3", "1501", "BSB", "2026-12-18T18:00", "CGH", "2026-12-18T19:40"),          # 3 com escala
              _vps("G3", "1502", "CGH", "2026-12-18T20:30", "GRU", "2026-12-18T21:20")),
    ]],
    "prices": [_vppr(1051.63, 65.38), _vppr(1165.93, 72.73), _vppr(900.0, 0), {"total": "x"}],
    # uma tarifa vale para vários voos; o mesmo voo aparece em tarifas mais caras (fica a mais barata)
    "recommendations": [{"itineraries": [[2, 9, 0, 3]], "prices": [0]}, {"itineraries": [[0, 1]], "prices": [1]},
                        {"itineraries": [[9]], "prices": [2]}, {"itineraries": [[1]], "prices": [3]}],
}


def test_vaidepromo_le_preco_do_pix_e_junta_com_o_google(monkeypatch):
    urls = []
    monkeypatch.setattr(p.requests, "get", lambda url, **kw: urls.append(url) or _Resp(VP_IDA))
    vp = p.buscar_escala("vp|ida|G3")
    assert urls == ["https://flights.vaidepromo.com.br/api/search/BSBSAO261218/1/0/0/Y/G3"]
    assert [(v.cia, v.saida, v.de, v.para, v.preco, v.preco_cartao, v.numero, v.fonte, v.milhas) for v in vp] == [
        ("GOL", "19:25", "BSB", "CGH", 986, 1052, "G3 1417", "vp", False),
        ("GOL", "20:35", "BSB", "CGH", 1093, 1166, "G3 1419", "vp", False)]
    assert vp[0].link == "https://www.vaidepromo.com.br/passagens-aereas/pesquisa/BSBSAO261218/1/0/0/Y/"
    p.buscar_escala("vp|volta|I8-AD")
    assert urls[-1] == "https://i8.flights.vaidepromo.com.br/api/search/SAOBSB261220/1/0/0/Y/I8?sub_carrier=AD"
    google = [_voo(1094, cia="GOL", saida="19:25", para="CGH", numero="G3 1417"),
              _voo(1050, cia="GOL", saida="20:35", para="CGH", numero="G3 1419")]
    kiwi = [p.replace(google[0], preco=1050, fonte="kiwi", link="https://www.kiwi.com/br/booking/?token=a")]
    lista = p.juntar(google, kiwi + vp)
    a, b = lista
    assert (a.preco, a.fonte, a.preco_direto) == (986, "vp", 1094)    # ganhou da Kiwi: compara com o Google
    assert (b.preco, b.fonte) == (1050, "")                          # mais caro que o Google: fica o do Google
    linha = p._linha_voo(1, a, {})
    assert "🏷️ Vai de Promo (Pix, cartão R$ 1.052, Google R$ 1.094)" in linha and "vaidepromo.com.br" in linha
    msgs = p.montar_mensagens(lista, lista, {})
    assert "🏷️ = mais barato na Vai de Promo" in msgs[1] and "(CGH)🏷️" in msgs[0] and "com milhas" not in msgs[1]
    com_milhas = [p.replace(a, milhas=True)]
    assert "Vai de Promo com milhas (Pix" in p._linha_voo(1, com_milhas[0], {})
    assert "\"Com milhas\"" in p.montar_mensagens(com_milhas, com_milhas, {})[1]


def test_vaidepromo_erro_vira_runtimeerror(monkeypatch):
    monkeypatch.setattr(p.time, "sleep", lambda s: None)

    class R(_Resp):
        status_code = 503
    monkeypatch.setattr(p.requests, "get", lambda url, **kw: R(
        {"errors": ["Worker search capacity temporarily unavailable"], "recommendations": []}))
    try:
        p.buscar_escala("vp|ida|WK-G3")
        raise AssertionError("devia falhar")
    except RuntimeError as e:
        assert "vp|ida|WK-G3" in str(e) and "503" in str(e) and "capacity" in str(e)
    monkeypatch.setattr(p.requests, "get", lambda url, **kw: _Resp({"detail": "not found"}))
    try:
        p.buscar_escala("vp|ida|G3")
        raise AssertionError("devia falhar")
    except RuntimeError as e:
        assert "vp|ida|G3" in str(e)


def test_vaidepromo_e_relida_toda_leitura_fora_do_rodizio(monkeypatch):
    monkeypatch.setattr(p.time, "sleep", lambda s: None)
    monkeypatch.setattr(p, "ESCALA_IDA", ["CWB", "POA", "FLN"])
    monkeypatch.setattr(p, "ESCALA_VOLTA", [])
    monkeypatch.setattr(p, "SKIPLAGGED", False)
    monkeypatch.setattr(p, "KIWI", False)
    monkeypatch.setattr(p, "PASSAGENSPROMO", False)
    monkeypatch.setattr(p, "VAIDEPROMO", ["G3", "I8-AD"])
    monkeypatch.setattr(p, "ESCALA_POR_RODADA", 1)
    lidas = []

    def falsa(chave):
        lidas.append(chave)
        if chave == "vp|volta|I8-AD":
            return [_voo(700, cia="Azul", saida="23:15", de="VCP", para="BSB", fonte="vp")]
        if chave == "vp|ida|G3":
            return [_voo(986, cia="GOL", saida="19:25", para="CGH", fonte="vp")]
        return []
    monkeypatch.setattr(p, "buscar_escala", falsa)
    tmp = {}
    ida, volta = p.atualizar_escalas(tmp)
    assert lidas[:4] == ["vp|ida|G3", "vp|ida|I8-AD", "vp|volta|G3", "vp|volta|I8-AD"] and len(lidas) == 7
    assert [v.preco for v in ida] == [986] and [v.preco for v in volta] == [700]   # cada uma no seu sentido
    lidas.clear()
    p.atualizar_escalas(tmp)
    assert len(lidas) == 5 and lidas[:4] == ["vp|ida|G3", "vp|ida|I8-AD", "vp|volta|G3", "vp|volta|I8-AD"]


# ---------- revisão wf_32bcdbf9-14d (06/12/2026) e Passagens Promo ----------

def _vppr_tarifa(total, pix, card, pcod, family, fare_basis="X1", breakdown=None):
    return {"total": total, "pcod": pcod, "service": {"discounts": {"pix": pix, "card": card}},
            "unitary": {"ADT": {"journeys": [{"segments": [{"family_code": family, "fare_basis": fare_basis}],
                                              "breakdown": breakdown or {}}]}}}


def test_vaidepromo_milhas_pela_tarifa_e_desconto_do_cartao():
    it = _vpit(_vps("LA", "3608", "GRU", "2026-12-20T21:00", "BSB", "2026-12-20T22:45"))
    def um(pr):
        return p.extrair_vaidepromo({"itineraries": [[it]], "prices": [pr],
                                     "recommendations": [{"itineraries": [[0]], "prices": [0]}]}, volta=True)[0]
    wk = um(_vppr_tarifa(1314.38, 73.07, 48.71, "WK", "1", "XJEX0N1"))     # WK vende a tarifa comum da cia
    assert (wk.preco, wk.preco_cartao, wk.milhas) == (1241, 1266, False)
    assert um(_vppr_tarifa(1338.93, 97.74, 0, "I8", "I8")).milhas           # família = fornecedor de milhas
    assert um(_vppr_tarifa(1000, 50, 0, "CK", "LI", "SMILES_CLUB")).milhas
    assert um(_vppr_tarifa(1000, 50, 0, "TS", "LI", breakdown={"milesWithoutClub": 62400})).milhas
    assert not um(_vppr_tarifa(1000, 50, None, "LA", "LA")).milhas           # a própria cia nunca é milhas


def test_vaidepromo_tem_metade_do_tempo_e_pula_servidor_fora(monkeypatch):
    monkeypatch.setattr(p.time, "sleep", lambda s: None)
    monkeypatch.setattr(p, "ESCALA_IDA", ["CWB", "POA"])
    monkeypatch.setattr(p, "ESCALA_VOLTA", [])
    monkeypatch.setattr(p, "SKIPLAGGED", False)
    monkeypatch.setattr(p, "KIWI", False)
    monkeypatch.setattr(p, "PASSAGENSPROMO", False)
    monkeypatch.setattr(p, "VAIDEPROMO", ["G3", "I8-G3", "I8-AD", "AD"])
    relogio = {"t": 0.0}
    monkeypatch.setattr(p.time, "monotonic", lambda: relogio["t"])
    lidas = []

    def falsa(chave):
        lidas.append(chave)
        if chave.startswith("vp|") and p.host_vp(chave) == "i8.flights":
            relogio["t"] += 17                       # servidor travado: timeout
            raise p.HostFora(chave + ": ReadTimeout")
        relogio["t"] += 1
        return []
    monkeypatch.setattr(p, "buscar_escala", falsa)
    tmp = {}
    p.atualizar_escalas(tmp, orcamento_s=60)
    # o 1º timeout no i8 pula as outras buscas do mesmo servidor; o rodízio roda depois
    assert lidas == ["vp|ida|G3", "vp|ida|I8-G3", "vp|ida|AD", "vp|volta|G3", "vp|volta|AD", "ida|CWB", "ida|POA"]
    # Vai de Promo lenta: no máximo metade do tempo; as que ficaram sem busca vão primeiro na próxima leitura
    lidas.clear()
    monkeypatch.setattr(p, "buscar_escala", lambda k: lidas.append(k) or relogio.__setitem__("t", relogio["t"] + 12)
                        or [])
    p.atualizar_escalas(tmp, orcamento_s=60)
    assert [k for k in lidas if k.startswith("vp|")] == ["vp|ida|I8-AD", "vp|volta|I8-G3", "vp|volta|I8-AD"]
    assert any(not k.startswith("vp|") for k in lidas)                     # o rodízio teve a outra metade


def test_mais_barata_do_dia_da_agencia_tem_marca_e_nota():
    google = [_voo(631, cia="GOL", saida="06:10", de="CGH", para="BSB", numero="G3 1400"),
              _voo(707, cia="GOL", saida="21:55", de="GRU", para="BSB", numero="G3 1462")]
    vp = [_voo(573, cia="GOL", saida="06:10", de="CGH", para="BSB", numero="G3 1400", fonte="vp",
               link=p.url_vaidepromo("SAO", "BSB", "2026-12-20"), preco_cartao=608)]
    volta = p.juntar(google, vp)
    ida = [_voo(1094, cia="GOL", saida="19:25", para="CGH", numero="G3 1417")]
    msgs = p.montar_mensagens(ida, volta, {})
    linha = [x for x in msgs[2].split("\n") if x.startswith("Mais barata do dia")][0]
    assert "🏷️ Vai de Promo (Pix, cartão R$ 608, Google R$ 631)" in linha and "vaidepromo.com.br" in linha
    assert "🏷️ = mais barato na Vai de Promo" in msgs[2]
    assert "🛒 abre o site da agência" not in msgs[0]           # nenhuma combinação da 1ª mensagem é de agência
    volta2 = p.juntar(google, [p.replace(vp[0], saida="21:55", de="GRU", numero="G3 1462", preco=639)])
    assert "Com 🏷️/🎫/🥝 o 🛒 abre o site da agência" in p.montar_mensagens(ida, volta2, {})[0]


def _ppf(cod, num, de, hora, para, hora2, total, dia=18):
    def ponto(iata, h):
        return {"iata": iata, "date": {"year": 2026, "month": 12, "day": dia},
                "time": {"hour": int(h[:2]), "minute": int(h[3:])}}
    seg = {"flightNumber": num, "marketingAirline": {"iata": cod}, "departure": ponto(de, hora),
           "destination": ponto(para, hora2)}
    return {"price": {"total": total}, "journey": {"segments": [seg]}}


PP_IDA = {"totalFlightsCount": 4, "flights": [
    _ppf("G3", "1417", "BSB", "19:25", "CGH", "21:15", 1058.94),
    _ppf("AD", "4525", "BSB", "19:20", "VCP", "21:00", 1816.22),
    _ppf("G3", "2117", "BSB", "19:10", "SJK", "20:50", 900.0),                 # fora de SP
    {"price": {"total": "x"}, "journey": None},                                # malformado
]}


def test_passagenspromo_espera_a_busca_terminar(monkeypatch):
    monkeypatch.setattr(p.time, "sleep", lambda s: None)
    respostas = []

    class S:
        def __init__(self):
            self.headers = {}

        def post(self, url, **kw):
            respostas.append(url)
            if url.endswith("/search"):
                assert kw["json"]["departureStation"] == "BSB" and kw["json"]["arrivalStation"] == "SAO"
                return _Resp({"searchKey": "k1"})
            return _Resp(lotes.pop(0))
    monkeypatch.setattr(p.requests, "Session", S)
    parcial = {"totalFlightsCount": 1, "flights": PP_IDA["flights"][:1]}
    lotes = [parcial, PP_IDA, PP_IDA]
    vs = p.buscar_escala("pp|ida")
    assert [(v.cia, v.saida, v.para, v.preco, v.numero, v.fonte) for v in vs] == [
        ("GOL", "19:25", "CGH", 1059, "G3 1417", "pp"), ("Azul", "19:20", "VCP", 1816, "AD 4525", "pp")]
    assert vs[0].link.startswith("https://app.passagenspromo.com.br/loja/flight-list?departureDate=2026-12-18")
    assert len(respostas) == 4                                  # criou a busca e leu até o total parar de crescer
    lotes = [parcial, PP_IDA, {"totalFlightsCount": 9, "flights": PP_IDA["flights"]}, PP_IDA]
    try:                                                        # nunca estabilizou: resultado parcial não entra
        p.buscar_escala("pp|ida")
        raise AssertionError("devia falhar")
    except RuntimeError as e:
        assert "pp|ida" in str(e)
    google = [_voo(1094, cia="GOL", saida="19:25", para="CGH", numero="G3 1417")]
    a = p.juntar(google, vs)[0]
    assert "🎫 Passagens Promo (Google R$ 1.094)" in p._linha_voo(1, a, {})
    assert "🎫 = mais barato na Passagens Promo" in p.montar_mensagens([a], [a], {})[1]
