"""Monitor de passagens (02/12/2026): leitura dos aria-labels do Google Flights, ordem, noite e regra de envio."""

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

    assert p.rodar() == 0 and len(enviados) == 3          # primeira leitura: manda a lista (3 mensagens)
    assert p.rodar() == 0 and len(enviados) == 3          # sem mudança: nada
    paginas["ida"] = PAGINA.replace("A partir de 995", "A partir de 899")
    assert p.rodar() == 0 and len(enviados) == 3          # mudou: espera confirmar
    assert p.rodar() == 0 and len(enviados) == 6          # confirmou: manda
    assert "🔻era R$ 995" in enviados[4]
