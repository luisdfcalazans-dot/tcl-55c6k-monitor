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


def test_mensagem_lista_noite_do_mais_barato_ao_mais_caro():
    ida = p.extrair_voos(PAGINA)
    texto = p.montar_mensagem(ida, ida, {})
    pos = [texto.index(x) for x in ("R$ 995</b> · LATAM · 20:45", "R$ 1.200", "R$ 1.381", "R$ 1.598")]
    assert pos == sorted(pos)
    assert "Mais barata do dia, qualquer horário: R$ 941" in texto
    assert "Ida + volta à noite" in texto and "R$ 1.990" in texto


def test_so_avisa_mudanca_confirmada(tmp_path, monkeypatch):
    monkeypatch.setattr(p, "ARQ_ESTADO", tmp_path / "passagens.json")
    monkeypatch.setattr(p, "ARQ_TEMP", tmp_path / "tmp.json")
    monkeypatch.setattr(p.time, "sleep", lambda s: None)
    enviados = []
    monkeypatch.setattr(p.notificar, "enviar", lambda t, silencioso=False: enviados.append(t) or True)
    paginas = {"ida": PAGINA, "volta": PAGINA}
    monkeypatch.setattr(p, "buscar", lambda o, d, data: p.extrair_voos(paginas["ida" if o == p.ORIGEM else "volta"]))

    assert p.rodar() == 0 and len(enviados) == 1          # primeira leitura: manda a lista
    assert p.rodar() == 0 and len(enviados) == 1          # sem mudança: nada
    paginas["ida"] = PAGINA.replace("A partir de 995", "A partir de 899")
    assert p.rodar() == 0 and len(enviados) == 1          # mudou: espera confirmar
    assert p.rodar() == 0 and len(enviados) == 2          # confirmou: manda
    assert "🔻era R$ 995" in enviados[1]
