"""Monitor de passagens aéreas (pedido de 02/12/2026): Brasília -> São Paulo, ida 18/12 e volta 20/12, de preferência à
noite, qualquer companhia. Fonte: Google Flights (a página pública já vem com a lista de voos de LATAM, GOL e Azul,
cada um com preço, horário e aeroporto no aria-label). Roda só na nuvem (.github/workflows/passagens.yml), em laço.

Manda pelo Telegram a lista organizada (do mais barato ao mais caro) na primeira leitura e depois só quando os preços
mudam. A mudança precisa aparecer em 2 leituras seguidas, para não mandar mensagem por oscilação momentânea da busca.
O estado (o que já foi enviado e o menor preço já visto) fica em docs/data/passagens.json.

"Desça na escala" (pedido de 03/12/2026): também lista bilhetes para outras cidades cujo 1º pouso é em SP (na volta,
em Brasília), quando saem mais baratos que o mesmo voo comprado direto. Fontes: Google Flights (buscas para as cidades
de ESCALA_IDA/_VOLTA) e Skiplagged (API pública do site, em dólar), em rodízio. A Kiwi.com (agência, em reais) entra
no mesmo rodízio e só aparece quando vende o voo mais barato que o Google (ou tem um voo que o Google não mostrou).

Uso: python -m monitor.passagens [--forcar]   (sai com código 3 quando o período acabou)
"""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import sys
import time
from dataclasses import asdict, dataclass, field, replace
from datetime import date
from pathlib import Path
from urllib.parse import urlencode

import requests

from . import config, notificar
from .util import agora


def _env(nome: str, padrao: str) -> str:
    v = os.environ.get(nome, "")
    return v.strip() if v.strip() else padrao


ORIGEM = _env("PASSAGENS_ORIGEM", "BSB")
DESTINO = _env("PASSAGENS_DESTINO", "SAO")          # SAO = Guarulhos, Congonhas e Viracopos (Campinas)
DATA_IDA = _env("PASSAGENS_IDA", "2026-12-18")
DATA_VOLTA = _env("PASSAGENS_VOLTA", "2026-12-20")
HORA_NOITE = int(_env("PASSAGENS_HORA_NOITE", "18"))  # "à noite" = saída a partir desta hora
MAX_LINHAS = int(_env("PASSAGENS_MAX_LINHAS", "8"))
MAX_COMBOS = int(_env("PASSAGENS_MAX_COMBOS", "5"))
INTERVALO_MIN = _env("PASSAGENS_INTERVALO_MIN", "5")  # só para o texto da mensagem; quem espera é o workflow

ARQ_ESTADO = config.DIR_DADOS / "passagens.json"
ARQ_TEMP = config.RAIZ / "logs" / "passagens_tmp.json"   # contador de falhas (não vai para o git)

URL_GF = "https://www.google.com/travel/flights"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                  "Chrome/131.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "pt-BR,pt;q=0.9",
}

AEROPORTOS = [("Guarulhos", "GRU"), ("Congonhas", "CGH"), ("Viracopos", "VCP"), ("Brasília", "BSB"),
              ("Brasilia", "BSB")]
DIAS = ["seg", "ter", "qua", "qui", "sex", "sáb", "dom"]


@dataclass
class Voo:
    preco: int
    cia: str
    saida: str      # "20:45"
    chegada: str
    de: str         # sigla do aeroporto
    para: str
    paradas: int
    duracao: str
    data: str = ""      # "2026-12-18"
    numero: str = ""    # código da cia + número do voo, ex. "G3 1724" (para o link de compra)
    # "Desça na escala" (pedido de 03/12/2026): o voo até SP (ou até Brasília, na volta) é o 1º trecho de um bilhete
    # para outra cidade. bilhete_ate = destino final do bilhete; trechos = todos os trechos do bilhete (link de compra)
    bilhete_ate: str = ""
    trechos: list = field(default_factory=list)
    preco_direto: int | None = None   # preço do mesmo voo comprado direto, quando o bilhete com escala sai mais barato
    bilhete_nome: str = ""            # nome da cidade final do bilhete, quando a fonte informa
    preco_usd: int | None = None      # Skiplagged: preço em centavos de dólar (vira real pela taxa dos voos diretos)
    fonte: str = ""                   # "" = Google Flights; "kiwi" = Kiwi.com; "vp" = Vai de Promo
    link: str = ""                    # link de compra próprio da fonte (Kiwi, Vai de Promo); vazio = reserva do Google
    preco_cartao: int | None = None   # Vai de Promo: o preço é o do Pix; este é o total no cartão
    milhas: bool = False              # Vai de Promo: passagem emitida com milhas pela agência

    @property
    def chave(self) -> str:
        return f"{self.cia}|{self.saida}|{self.de}|{self.para}"

    @property
    def noite(self) -> bool:
        return int(self.saida[:2]) >= HORA_NOITE


def _sigla(nome: str) -> str:
    for trecho, sigla in AEROPORTOS:
        if trecho.lower() in nome.lower():
            return sigla
    return nome.replace("Aeroporto Internacional de ", "").replace("Aeroporto de ", "")[:20]


_RE_VOO = re.compile(
    r"A partir de (?P<preco>[\d.,]+) Reais brasileiros\.\s*(?P<tipo>Voo direto|Voo com (?P<n>\d+) paradas?)"
    r"(?: da| de)? (?P<cia>[^.]+?)\.(?:.*?)Sai do aeroporto (?P<de>.+?) às (?P<saida>\d{1,2}:\d{2})"
    r".*?chega no aeroporto (?P<para>.+?) às (?P<chegada>\d{1,2}:\d{2}).*?Duração total: (?P<dur>[^.]+)\.",
    re.S,
)


# Trecho de voo nos dados da página: [null,null,<operadora ou null>,"BSB","…","…","VCP",null,[9,5],null,[10,45],…
# [2026,12,18],[2026,12,18],["G3","1724",null,"Gol"]  (hora cheia vem sem o minuto: [19]; meia-noite
# vem como null: [null,50]; chegada no dia seguinte troca o null entre os horários por 1)
_RE_TRECHO = re.compile(
    r'\[null,null,(?:null|"[^"]*"),"([A-Z]{3})","[^"]*","[^"]*","([A-Z]{3})",null,\[(\d+|null)(?:,(\d+))?\],(?:null|\d+),'
    r'\[(?:\d+|null)(?:,\d+)?\].{0,400}?\["([A-Z0-9]{2})","(\d{1,4})",null,"[^"]*"\]',
    re.S,
)


CODIGO_CIA = {"GOL": "G3", "LATAM": "LA", "Azul": "AD"}
NOME_CIA = {c: n for n, c in CODIGO_CIA.items()}


def _numeros(pagina: str) -> dict[tuple[str, str, str, str], str]:
    """(código da cia, de, para, saída) -> "G3 1724", lido dos dados da página (os aria-labels não trazem o número
    do voo). Meia-noite vem como null: [null,30] = 00:30."""
    out: dict[tuple[str, str, str, str], str] = {}
    for m in _RE_TRECHO.finditer(pagina):
        h = 0 if m[3] == "null" else int(m[3])
        out.setdefault((m[5], m[1], m[2], f"{h:02d}:{int(m[4] or 0):02d}"), f"{m[5]} {m[6]}")
    return out


def extrair_voos(pagina: str, data: str = "") -> list[Voo]:
    """Lê os voos dos aria-labels da página do Google Flights; repetidos ficam com o menor preço."""
    numeros = _numeros(pagina)
    voos: dict[str, Voo] = {}
    for m in re.finditer(r'aria-label="(A partir de [^"]+)"', pagina):
        texto = html.unescape(m.group(1))
        r = _RE_VOO.search(texto)
        if not r:
            continue
        preco = int(re.sub(r"\D", "", r["preco"]))
        cia = r["cia"].strip()
        cia = {"Gol": "GOL"}.get(cia, cia)
        v = Voo(preco=preco, cia=cia, saida=r["saida"].zfill(5), chegada=r["chegada"].zfill(5),
                de=_sigla(r["de"]), para=_sigla(r["para"]), paradas=int(r["n"] or 0),
                duracao=r["dur"].strip(), data=data)
        if v.paradas == 0:
            v.numero = numeros.get((CODIGO_CIA.get(v.cia, ""), v.de, v.para, v.saida), "")
        if v.chave not in voos or v.preco < voos[v.chave].preco:
            voos[v.chave] = v
    return sorted(voos.values(), key=lambda v: (v.preco, v.saida))


AEROPORTOS_SP = {"GRU", "CGH", "VCP"}
# Cidades buscadas para o "desça na escala" (varredura de 03/12/2026: as que têm voo saindo de Brasília com o 1º pouso
# em SP, e saindo de SP com o 1º pouso em Brasília). Dá para trocar pelas variáveis PASSAGENS_ESCALA_IDA/_VOLTA.
CIDADES = {
    "POA": "Porto Alegre", "FLN": "Florianópolis", "CWB": "Curitiba", "NVT": "Navegantes", "JOI": "Joinville",
    "IGU": "Foz do Iguaçu", "LDB": "Londrina", "MGF": "Maringá", "CXJ": "Caxias do Sul", "CGR": "Campo Grande",
    "UDI": "Uberlândia", "RAO": "Ribeirão Preto", "SJP": "S. J. do Rio Preto", "CAC": "Cascavel", "GIG": "Rio (Galeão)",
    "CNF": "BH (Confins)", "VIX": "Vitória", "PMW": "Palmas", "GYN": "Goiânia", "CGB": "Cuiabá", "MAO": "Manaus",
    "REC": "Recife", "SSA": "Salvador", "MCZ": "Maceió", "JPA": "João Pessoa", "RBR": "Rio Branco", "THE": "Teresina",
    "FOR": "Fortaleza", "SLZ": "São Luís", "MAB": "Marabá", "BEL": "Belém",
}
ESCALA_IDA = _env("PASSAGENS_ESCALA_IDA", "POA,FLN,CWB,NVT,JOI,IGU,LDB,MGF,CXJ,CGR,UDI,RAO,SJP,CAC,GIG,CNF,VIX").split(",")
ESCALA_VOLTA = _env("PASSAGENS_ESCALA_VOLTA", "PMW,GYN,CGB,MAO,REC,SSA,MCZ,JPA,RBR,THE,FOR,SLZ,MAB,BEL").split(",")
ESCALA_POR_RODADA = int(_env("PASSAGENS_ESCALA_POR_RODADA", "8"))   # buscas relidas a cada leitura (rodízio)
# Skiplagged (pedido de 03/12/2026): site de "desça na escala" que acha bilhetes para destinos fora da lista acima.
# Uma busca por aeroporto de SP em cada sentido. Preço em dólar, convertido pela taxa dos voos diretos que aparecem
# nos dois sites (em 03/12 deu 5,655, igual ao câmbio do dia). PASSAGENS_SKIPLAGGED=0 desliga.
SKIPLAGGED = _env("PASSAGENS_SKIPLAGGED", "1") != "0"
URL_SK = "https://skiplagged.com/api/search.php"
MIN_PARES_TAXA = 5     # voos diretos em comum (Google x Skiplagged) para confiar na taxa do dólar
# Kiwi.com (pedido de 03/12/2026): agência que vende em reais e tem bilhete "desça na escala" próprio (hidden city).
# API GraphQL do site, sem login e sem token (conferido em 03/12): no máximo 25 voos por busca, então uma busca por
# aeroporto de SP em cada sentido. Em 03/12 os voos da noite saíam R$ 10 a R$ 170 mais caros que no Google e não havia
# "desça na escala" nessa rota: o Kiwi só aparece na lista quando ganha do Google (ou tem um voo que o Google não
# mostrou). PASSAGENS_KIWI=0 desliga.
KIWI = _env("PASSAGENS_KIWI", "1") != "0"
URL_KW = "https://api.skypicker.com/umbrella/v2/graphql?featureName=SearchOneWayItinerariesQuery"
_Q_KW = """query SearchOneWayItinerariesQuery($search: SearchOnewayInput $filter: ItinerariesFilterInput
  $options: ItinerariesOptionsInput) {
  onewayItineraries(search: $search, filter: $filter, options: $options) {
    __typename
    ... on AppError { error: message }
    ... on Itineraries {
      itineraries {
        __typename
        ... on ItineraryOneWay {
          price { amount }
          travelHack { isTrueHiddenCity isThrowawayTicket }
          bookingOptions { edges { node { bookingUrl price { amount } } } }
          sector { sectorSegments { segment {
            source { localTime station { code } }
            destination { localTime station { code } }
            code carrier { code name }
            hiddenDestination { code city { name } }
          } } }
        }
      }
    }
  }
}"""
# Vai de Promo (pedido de 06/12/2026: "adicione o Skyscanner... e mais sites"). O Skyscanner bloqueia robô (captcha
# PerimeterX), mas o preço mais baixo que ele mostrava nos voos da noite era o da Vai de Promo: agência brasileira com
# selo RA1000 no Reclame Aqui. A API de busca do site responde sem login nem token, em reais (conferido em 06/12; bateu
# com o Skyscanner: GOL 19:25 R$ 986,25 no Pix). Uma busca por fornecedor: as cias (G3, AD, LA) e os de milhas
# ("I8-G3" = fornecedor I8 emitindo com milhas da GOL). Como é a fonte que mais acha preço baixo, é relida a cada
# leitura, fora do rodízio. PASSAGENS_VAIDEPROMO=0 desliga.
VAIDEPROMO = [x.strip() for x in _env("PASSAGENS_VAIDEPROMO", "G3,AD,LA,I8-G3,I8-AD,I8-LA,WK-G3,WK-AD,WK-LA,TS-G3,"
                                      "TS-AD,TS-LA,CK-G3").split(",") if x.strip() and x.strip() != "0"]
HOST_VP = {"I8": "i8.flights", "WK": "wb.flights", "TS": "ts.flights", "CK": "ck.flights"}   # o resto: flights
ESCALA_VALIDADE_H = 3          # resultado de escala mais velho que isso não entra na lista
ESCALA_ORCAMENTO_S = int(_env("PASSAGENS_ESCALA_ORCAMENTO_S", "200"))   # tempo máximo das buscas extras por leitura


def _hm(x) -> str:
    """[20,45] -> "20:45"; o Google omite zeros: [19] = 19:00, [null,50] = 00:50."""
    x = x or []
    h = x[0] if len(x) > 0 and x[0] else 0
    m = x[1] if len(x) > 1 and x[1] else 0
    return f"{h:02d}:{m:02d}"


def _data(x) -> str:
    return f"{x[0]:04d}-{x[1]:02d}-{x[2]:02d}" if x and len(x) >= 3 else ""


def extrair_itinerarios(pagina: str) -> list[Voo] | None:
    """Todos os itinerários (diretos e com escala) dos dados estruturados da página (bloco ds:1): companhia, trechos
    com aeroportos, horários e número do voo, e o preço. None se o bloco não vier (página de consentimento, layout
    novo): é falha, não "nenhum voo" (senão o cache apagaria o dado bom e geraria alerta falso)."""
    m = re.search(r"AF_initDataCallback\(\{key: 'ds:1', hash: '\d+', data:(.*?), sideChannel: \{\}\}\);</script>",
                  pagina, re.S)
    if not m:
        return None
    try:
        dados = json.loads(m.group(1))
    except ValueError:
        return None
    if not isinstance(dados, list):
        return None
    out: list[Voo] = []
    for idx in (2, 3):     # 2 = "principais voos", 3 = demais
        try:
            lista = dados[idx][0] or []
        except (IndexError, TypeError):
            continue
        for it in lista:
            try:
                preco = int(it[1][0][1])
                info = it[0]
                trechos = [{"de": s[3], "para": s[6], "saida": _hm(s[8]), "chegada": _hm(s[10]),
                            "data": _data(s[20]), "numero": f"{s[22][0]} {s[22][1]}"} for s in info[2]]
                nome = (info[1] or [info[0]])[0]
            except (IndexError, TypeError, ValueError, KeyError):
                continue
            if not trechos:
                continue
            nome = {"Gol": "GOL"}.get(nome, nome)
            out.append(Voo(preco=preco, cia=nome, saida=trechos[0]["saida"], chegada=trechos[-1]["chegada"],
                           de=trechos[0]["de"], para=trechos[-1]["para"], paradas=len(trechos) - 1, duracao="",
                           data=trechos[0]["data"], numero=trechos[0]["numero"] if len(trechos) == 1 else "",
                           trechos=trechos))
    return out


def extrair_skiplagged(d: dict) -> list[Voo]:
    """Itinerários da resposta da API do Skiplagged (format=v3), no mesmo formato de extrair_itinerarios, com o preço
    em centavos de dólar em preco_usd (preco fica 0 até a conversão)."""
    fl = d.get("flights") or {}
    nomes = {k: (c.get("display_city") or c.get("name") or k) for k, c in (d.get("cities") or {}).items()
             if isinstance(c, dict)}
    out: list[Voo] = []
    for it in ((d.get("itineraries") or {}).get("outbound") or []):
        try:
            usd = int(it["one_way_price"])
            segs = fl[it["flight"]]["segments"]
            trechos = [{"de": s["departure"]["airport"], "para": s["arrival"]["airport"],
                        "saida": s["departure"]["time"][11:16], "chegada": s["arrival"]["time"][11:16],
                        "data": s["departure"]["time"][:10], "numero": f'{s["airline"]} {s["flight_number"]}'}
                       for s in segs]
            cia = NOME_CIA.get(segs[0]["airline"], segs[0]["airline"])
        except (KeyError, TypeError, ValueError, IndexError):
            continue
        if not trechos:
            continue
        final = trechos[-1]["para"]
        out.append(Voo(preco=0, cia=cia, saida=trechos[0]["saida"], chegada=trechos[-1]["chegada"],
                       de=trechos[0]["de"], para=final, paradas=len(trechos) - 1, duracao="", data=trechos[0]["data"],
                       numero=trechos[0]["numero"] if len(trechos) == 1 else "", trechos=trechos,
                       bilhete_nome=nomes.get(final, ""), preco_usd=usd))
    return out


def taxa_dolar(google: list[Voo], skiplagged: list[Voo]) -> float | None:
    """Reais por dólar dos preços do Skiplagged: mediana de (preço no Google / preço no Skiplagged) nos voos diretos
    que aparecem nos dois (mesmo número de voo e horário)."""
    reais = {(v.numero, v.saida): v.preco for v in google if v.numero and not v.bilhete_ate and v.preco_usd is None}
    r = sorted(reais[(v.numero, v.saida)] / (v.preco_usd / 100) for v in skiplagged
               if v.preco_usd and v.paradas == 0 and not v.bilhete_ate and (v.numero, v.saida) in reais)
    if len(r) < MIN_PARES_TAXA:
        return None
    meio = len(r) // 2
    return round(r[meio] if len(r) % 2 else (r[meio - 1] + r[meio]) / 2, 3)


def em_reais(voos: list[Voo], taxa: float | None) -> list[Voo]:
    """Converte os bilhetes do Skiplagged para reais; tira os diretos dele (só servem para a taxa)."""
    out = []
    for v in voos:
        if v.preco_usd is None:
            out.append(v)
        elif v.bilhete_ate and taxa:
            out.append(replace(v, preco=round(v.preco_usd / 100 * taxa)))
    return out


# o site da Kiwi só abre a busca pelo nome da cidade (com sigla de aeroporto a página vem vazia; conferido em 03/12)
SLUG_KW = {"BSB": "brasilia-distrito-federal-brasil", **{a: "sao-paulo-sao-paulo-brasil" for a in AEROPORTOS_SP}}


def url_kiwi(de: str, para: str, data: str) -> str:
    """Busca do dia no site da Kiwi (link reserva, quando o da compra não vier)."""
    return (f"https://www.kiwi.com/br/search/results/{SLUG_KW.get(de, de.lower())}/{SLUG_KW.get(para, para.lower())}/"
            f"{data}/no-return")


def extrair_kiwi(d: dict) -> list[Voo]:
    """Voos sem escala da resposta da Kiwi (preço em reais). Bilhete "desça na escala" da Kiwi vem como um trecho só
    até SP com hiddenDestination = destino final do bilhete. Com escala no meio não serve (o 1º pouso não é o destino)."""
    o = ((d or {}).get("data") or {}).get("onewayItineraries") or {}
    if o.get("__typename") != "Itineraries":
        raise ValueError(str(o.get("error") or o.get("__typename") or (d or {}).get("errors") or "sem dados")[:80])
    out: list[Voo] = []
    for it in o.get("itineraries") or []:
        try:     # um item malformado é pulado; nunca derruba a leitura
            segs = [s["segment"] for s in it["sector"]["sectorSegments"]]
            if len(segs) != 1:
                continue
            s = segs[0]
            de, para = str(s["source"]["station"]["code"]), str(s["destination"]["station"]["code"])
            saida, chegada = str(s["source"]["localTime"]), str(s["destination"]["localTime"])
            if not re.match(r"\d{4}-\d\d-\d\dT\d\d:\d\d", saida) or not re.match(r"\d{4}-\d\d-\d\dT\d\d:\d\d", chegada):
                continue
            preco = round(float(it["price"]["amount"]))
            numero = f'{s["carrier"]["code"]} {s["code"]}'
            cia = NOME_CIA.get(s["carrier"]["code"], s["carrier"].get("name") or s["carrier"]["code"])
            oculto = s.get("hiddenDestination") or {}
            edges = (it.get("bookingOptions") or {}).get("edges") or []
            node = ((edges[0] or {}).get("node") or {}) if edges else {}
            url = str(node.get("bookingUrl") or "")
            if url.startswith("/"):
                url = "https://www.kiwi.com" + url
            if not url.startswith("https://"):
                url = url_kiwi(de, para, saida[:10])
            out.append(Voo(preco=preco, cia=str(cia), saida=saida[11:16], chegada=chegada[11:16], de=de, para=para,
                           paradas=0, duracao="", data=saida[:10], numero=numero,
                           bilhete_ate=str(oculto.get("code") or ""),
                           bilhete_nome=str((oculto.get("city") or {}).get("name") or ""), fonte="kiwi", link=url))
        except (KeyError, TypeError, ValueError, IndexError, AttributeError):
            continue
    return out


def buscar_kiwi(chave: str) -> list[Voo]:
    """ "kw|ida|GRU" = Kiwi Brasília -> Guarulhos; "kw|volta|CGH" = Kiwi Congonhas -> Brasília."""
    _, modo, aero = chave.split("|")
    de, para, data = (ORIGEM, aero, DATA_IDA) if modo == "ida" else (aero, ORIGEM, DATA_VOLTA)
    v = {"search": {"itinerary": {"source": {"ids": [f"Station:airport:{de}"]},
                                  "destination": {"ids": [f"Station:airport:{para}"]},
                                  "outboundDepartureDate": {"start": f"{data}T00:00:00", "end": f"{data}T23:59:59"}},
                    "passengers": {"adults": 1, "children": 0, "infants": 0, "adultsHoldBags": [0],
                                   "adultsHandBags": [0], "childrenHoldBags": [], "childrenHandBags": []},
                    "cabinClass": {"cabinClass": "ECONOMY", "applyMixedClasses": False}},
         "filter": {"allowChangeInboundDestination": True, "allowChangeInboundSource": True,
                    "allowDifferentStationConnection": True, "enableSelfTransfer": True,
                    "enableThrowAwayTicketing": True, "enableTrueHiddenCity": True, "transportTypes": ["FLIGHT"],
                    "contentProviders": ["KIWI", "FRESH"], "flightsApiLimit": 25, "limit": 25},
         "options": {"sortBy": "PRICE", "contentProviders": ["KIWI", "FRESH"], "currency": "brl", "apiUrl": None,
                     "locale": "br", "market": "br", "partner": "skypicker", "partnerMarket": "br",
                     "affilID": "skypicker", "storeSearch": False, "serverToken": None, "searchSessionId": None}}
    try:
        r = requests.post(URL_KW, json={"query": _Q_KW, "variables": v}, timeout=20,
                          headers={"User-Agent": HEADERS["User-Agent"], "content-type": "application/json",
                                   "Origin": "https://www.kiwi.com", "Referer": "https://www.kiwi.com/"})
        if r.status_code != 200:
            raise RuntimeError(f"{chave}: HTTP {r.status_code}")
        return extrair_kiwi(r.json())
    except (requests.RequestException, ValueError) as e:
        raise RuntimeError(f"{chave}: {type(e).__name__} {str(e)[:60]}") from None


def url_vaidepromo(de: str, para: str, data: str) -> str:
    """Busca do dia no site da Vai de Promo (lá o usuário escolhe o voo; o preço do Pix aparece em destaque)."""
    return f"https://www.vaidepromo.com.br/passagens-aereas/pesquisa/{de}{para}{data[2:4]}{data[5:7]}{data[8:10]}/1/0/0/Y/"


def _milhas_vp(pr: dict) -> bool:
    """Tarifa emitida com milhas: nos fornecedores de milhas (I8, CK, TS) a família da tarifa é o próprio código do
    fornecedor, e na GOL vem fare_basis SMILES_CLUB / milesWithoutClub. O WK vende a tarifa comum da cia (mesma
    fare_basis e família), então não conta como milhas (revisão de 06/12, conferido nas respostas reais)."""
    pcod = str(pr.get("pcod") or "")
    for j in ((pr.get("unitary") or {}).get("ADT") or {}).get("journeys") or []:
        if "milesWithoutClub" in (j.get("breakdown") or {}):
            return True
        for s in j.get("segments") or []:
            if s.get("fare_basis") == "SMILES_CLUB" or (pcod and pcod not in NOME_CIA and s.get("family_code") == pcod):
                return True
    return False


def extrair_vaidepromo(d: dict, volta: bool) -> list[Voo]:
    """Voos sem escala da resposta da Vai de Promo. Cada "recommendation" é um preço que vale para uma lista de
    itinerários (vários voos com a mesma tarifa). Preço = total (tarifa + taxas + taxa de serviço da agência) menos o
    desconto do Pix, que é o número que o site e o Skyscanner mostram; no cartão, menos o desconto do cartão."""
    if not isinstance(d, dict) or not isinstance(d.get("recommendations"), list):
        raise ValueError(str((d or {}).get("errors") if isinstance(d, dict) else d)[:80] or "sem dados")
    its = (d.get("itineraries") or [[]])[0] or []
    precos = d.get("prices") or []
    melhor: dict[str, Voo] = {}
    for rec in d["recommendations"]:
        try:     # um item malformado é pulado; nunca derruba a leitura
            pr = precos[rec["prices"][0]]
            total = float(pr["total"])
            descontos = (pr.get("service") or {}).get("discounts") or {}
            preco = round(total - float(descontos.get("pix") or 0))
            cartao = round(total - float(descontos.get("card") or 0))
            milhas = _milhas_vp(pr)
            indices = list(rec["itineraries"][0])
        except (KeyError, TypeError, ValueError, IndexError, AttributeError):
            continue
        if preco <= 0:
            continue
        for idx in indices:
            try:
                segs = [s for j in its[idx]["journeys"] for s in j["segments"]]
                if len(segs) != 1:
                    continue
                s = segs[0]
                de, para = str(s["departure"]["location"]), str(s["arrival"]["location"])
                ok = (de in AEROPORTOS_SP and para == ORIGEM) if volta else (de == ORIGEM and para in AEROPORTOS_SP)
                saida, chegada = str(s["departure"]["date"]), str(s["arrival"]["date"])
                if not ok or not re.match(r"\d{4}-\d\d-\d\dT\d\d:\d\d", saida) or \
                        not re.match(r"\d{4}-\d\d-\d\dT\d\d:\d\d", chegada):
                    continue
                cod = str(s["marketing_carrier_code"])
                v = Voo(preco=preco, cia=NOME_CIA.get(cod, cod), saida=saida[11:16], chegada=chegada[11:16], de=de,
                        para=para, paradas=0, duracao="", data=saida[:10], numero=f"{cod} {s['flight_number']}",
                        fonte="vp", link=url_vaidepromo(ORIGEM if not volta else DESTINO,
                                                        DESTINO if not volta else ORIGEM, saida[:10]),
                        preco_cartao=cartao if cartao != preco else None, milhas=milhas)
                if v.chave not in melhor or v.preco < melhor[v.chave].preco:
                    melhor[v.chave] = v
            except (KeyError, TypeError, ValueError, IndexError, AttributeError):
                continue
    return sorted(melhor.values(), key=lambda v: (v.preco, v.saida))


class HostFora(RuntimeError):
    """Timeout ou erro de conexão: as outras buscas no mesmo servidor ficam para a próxima leitura."""


def host_vp(chave: str) -> str:
    """ "vp|volta|I8-AD" -> "i8.flights" (cada fornecedor de milhas tem servidor próprio)."""
    return HOST_VP.get(chave.split("|")[-1].partition("-")[0], "flights")


def buscar_vaidepromo(chave: str) -> list[Voo]:
    """ "vp|ida|G3" = Vai de Promo Brasília -> SP (todos os aeroportos), tarifa da GOL; "vp|volta|I8-AD" = SP ->
    Brasília, fornecedor I8 com milhas da Azul. Timeout curto (são 26 buscas por leitura); o 503 "Worker search
    capacity temporarily unavailable" dos fornecedores de milhas ganha uma 2ª tentativa."""
    _, modo, forn = chave.split("|")
    prov, _, sub = forn.partition("-")
    de, para, data = (ORIGEM, DESTINO, DATA_IDA) if modo == "ida" else (DESTINO, ORIGEM, DATA_VOLTA)
    url = (f"https://{host_vp(chave)}.vaidepromo.com.br/api/search/"
           f"{de}{para}{data[2:4]}{data[5:7]}{data[8:10]}/1/0/0/Y/{prov}" + (f"?sub_carrier={sub}" if sub else ""))
    for tentativa in range(2):
        try:
            r = requests.get(url, timeout=(5, 12), headers={"User-Agent": HEADERS["User-Agent"],
                                                            "Accept": "application/json, text/plain, */*",
                                                            "Accept-Language": "pt-BR,pt;q=0.9",
                                                            "Origin": "https://www.vaidepromo.com.br",
                                                            "Referer": "https://www.vaidepromo.com.br/"})
        except (requests.Timeout, requests.ConnectionError) as e:
            raise HostFora(f"{chave}: {type(e).__name__}") from None
        except requests.RequestException as e:
            raise RuntimeError(f"{chave}: {type(e).__name__}") from None
        if r.status_code == 503 and tentativa == 0:
            time.sleep(1.5)
            continue
        break
    try:
        d = r.json()
    except ValueError:
        raise RuntimeError(f"{chave}: HTTP {r.status_code} sem JSON") from None
    if r.status_code != 200:
        erro = (d.get("errors") or [""])[0] if isinstance(d, dict) and isinstance(d.get("errors"), list) else ""
        raise RuntimeError(f"{chave}: HTTP {r.status_code} {str(erro)[:60]}")
    try:
        return extrair_vaidepromo(d, volta=(modo == "volta"))
    except ValueError as e:
        raise RuntimeError(f"{chave}: {e}") from None


# Passagens Promo (06/12/2026): agência da Oner Travel, API do site no AWS API Gateway. Em 06/12 saía R$ 20-40 abaixo
# do Google nos voos da GOL, mas acima da Vai de Promo; serve de reserva. A busca é assíncrona (cria a busca e lê o
# resultado ~10 s depois, ~30 s no total), então fica no rodízio. PASSAGENS_PASSAGENSPROMO=0 desliga.
PASSAGENSPROMO = _env("PASSAGENS_PASSAGENSPROMO", "1") != "0"
URL_PP = "https://serverless.api.onertravel.com/api/flight/v1"
_H_PP = {"Accept": "application/json, text/plain, */*", "Accept-Language": "pt-BR,pt;q=0.9",
         "Origin": "https://app.passagenspromo.com.br", "Referer": "https://app.passagenspromo.com.br/",
         "Content-Type": "application/json", "Authorization": "Bearer ", "Language": "4", "Currency": "1",
         "Currencie": "1", "Platform": "WEBAPP", "InstitutionId": "41", "AgentId": "86185",
         "ApplicationAccessType": "1", "ApplicationName": "PASSAGENSPROMO"}


def url_passagenspromo(de: str, para: str, data: str) -> str:
    """Busca do dia no site da Passagens Promo (SAO = todos os aeroportos de SP)."""
    return "https://app.passagenspromo.com.br/loja/flight-list?" + urlencode({
        "departureDate": data, "returnDate": "", "isRoundTrip": "false", "adultsCount": 1, "infantCount": 0,
        "childCount": 0, "teenagerCount": 0, "departureIata": de, "arrivalIata": para,
        "isDepartureIataCity": str(de == "SAO").lower(), "isArrivalIataCity": str(para == "SAO").lower(),
        "departureName": de, "departureCity": de, "arrivalName": para, "arrivalCity": para, "source": "f"})


def _hm_pp(t: dict) -> str:
    return f"{int(t['hour']):02d}:{int(t['minute']):02d}"


def extrair_passagenspromo(d: dict, volta: bool) -> list[Voo]:
    """Voos sem escala da Passagens Promo; preço = total (tarifa + taxas + taxa de serviço da agência)."""
    if not isinstance(d, dict) or not isinstance(d.get("flights"), list):
        raise ValueError("sem dados")
    melhor: dict[str, Voo] = {}
    for f in d["flights"]:
        try:     # um item malformado é pulado; nunca derruba a leitura
            segs = f["journey"]["segments"]
            if len(segs) != 1:
                continue
            s = segs[0]
            de, para = str(s["departure"]["iata"]), str(s["destination"]["iata"])
            if not ((de in AEROPORTOS_SP and para == ORIGEM) if volta else (de == ORIGEM and para in AEROPORTOS_SP)):
                continue
            dt = s["departure"]["date"]
            data = f"{int(dt['year']):04d}-{int(dt['month']):02d}-{int(dt['day']):02d}"
            preco = round(float(f["price"]["total"]))
            if preco <= 0:
                continue
            cod = str(s["marketingAirline"]["iata"])
            v = Voo(preco=preco, cia=NOME_CIA.get(cod, cod), saida=_hm_pp(s["departure"]["time"]),
                    chegada=_hm_pp(s["destination"]["time"]), de=de, para=para, paradas=0, duracao="", data=data,
                    numero=f"{cod} {s['flightNumber']}", fonte="pp",
                    link=url_passagenspromo(DESTINO if volta else ORIGEM, ORIGEM if volta else DESTINO, data))
            if v.chave not in melhor or v.preco < melhor[v.chave].preco:
                melhor[v.chave] = v
        except (KeyError, TypeError, ValueError, IndexError, AttributeError):
            continue
    return sorted(melhor.values(), key=lambda v: (v.preco, v.saida))


def buscar_passagenspromo(chave: str, espera: float = 8.0, intervalo: float = 6.0, leituras: int = 4) -> list[Voo]:
    """ "pp|ida" / "pp|volta". Cria a busca e lê o resultado até o total de voos parar de crescer (busca terminada);
    resultado parcial não entra (levanta erro e o rodízio guarda o dado anterior)."""
    _, modo = chave.split("|")
    de, para, data = (ORIGEM, DESTINO, DATA_IDA) if modo == "ida" else (DESTINO, ORIGEM, DATA_VOLTA)
    s = requests.Session()
    s.headers.update({**_H_PP, "User-Agent": HEADERS["User-Agent"]})
    try:
        r = s.post(f"{URL_PP}/search", headers={"isPackage": "false"}, timeout=(5, 15),
                   json={"departureDate": data, "departureStation": de, "arrivalStation": para,
                         "paxAdtCount": 1, "paxChdCount": 0, "paxInfCount": 0})
        busca = (r.json() or {}).get("searchKey") if r.status_code == 200 else None
        if not busca:
            raise RuntimeError(f"{chave}: HTTP {r.status_code} sem searchKey")
        antes = None
        for i in range(leituras):
            time.sleep(espera if i == 0 else intervalo)
            r = s.post(f"{URL_PP}/search/outbound", timeout=(5, 15),
                       json={"searchKey": busca, "page": 1, "pageSize": 100, "filter": {"maxStopsEnum": 0},
                             "ordinationEnum": 0})
            if r.status_code != 200:
                raise RuntimeError(f"{chave}: HTTP {r.status_code}")
            d = r.json()
            n = d.get("totalFlightsCount") if isinstance(d, dict) else None
            if isinstance(d, dict) and d.get("flights") and n is not None and n == antes:
                return extrair_passagenspromo(d, volta=(modo == "volta"))
            antes = n
        raise RuntimeError(f"{chave}: a busca não terminou a tempo")
    except (requests.RequestException, ValueError, AttributeError) as e:
        raise RuntimeError(f"{chave}: {type(e).__name__}") from None


def desca_na_escala(itinerarios: list[Voo], volta: bool) -> list[Voo]:
    """Bilhetes com escala cujo 1º pouso é onde o usuário quer ficar: na ida, sai de Brasília e pousa primeiro em SP;
    na volta, sai de SP e pousa primeiro em Brasília. Vira um "voo" do 1º trecho, com o preço do bilhete inteiro."""
    out = []
    for v in itinerarios:
        if v.paradas < 1 or not v.trechos:
            continue
        t0 = v.trechos[0]
        ok = (t0["de"] in AEROPORTOS_SP and t0["para"] == ORIGEM) if volta else \
             (t0["de"] == ORIGEM and t0["para"] in AEROPORTOS_SP)
        if ok:
            out.append(replace(v, saida=t0["saida"], chegada=t0["chegada"], de=t0["de"], para=t0["para"], paradas=0,
                               numero=t0["numero"], data=t0["data"], bilhete_ate=v.trechos[-1]["para"]))
    return out


def juntar(diretos: list[Voo], escala: list[Voo]) -> list[Voo]:
    """Cada voo físico (mesma cia, horário e aeroportos) aparece uma vez, pelo jeito mais barato de comprar."""
    melhor: dict[str, Voo] = {v.chave: v for v in diretos}
    for v in escala:
        atual = melhor.get(v.chave)
        if atual is None or v.preco < atual.preco:
            # preco_direto = o do Google (voo direto): se quem perdeu já era de agência, herda o dele
            direto = atual.preco if atual is not None and not atual.bilhete_ate and not atual.fonte else \
                (atual.preco_direto if atual is not None else None)
            melhor[v.chave] = replace(v, preco_direto=direto)
    return sorted(melhor.values(), key=lambda v: (v.preco, v.saida))


def url_busca(origem: str, destino: str, data: str) -> str:
    return URL_GF + "?" + urlencode({"q": f"Flights to {destino} from {origem} on {data} oneway",
                                     "curr": "BRL", "hl": "pt-BR", "gl": "BR"})


def _pb_varint(n: int) -> bytes:
    out = b""
    while True:
        b, n = n & 0x7F, n >> 7
        if not n:
            return out + bytes([b])
        out += bytes([b | 0x80])


def _pb_num(campo: int, v: int) -> bytes:
    return _pb_varint(campo << 3) + _pb_varint(v)


def _pb_txt(campo: int, v: bytes | str) -> bytes:
    v = v.encode() if isinstance(v, str) else v
    return _pb_varint((campo << 3) | 2) + _pb_varint(len(v)) + v


def url_compra(v: Voo) -> str:
    """Página de reserva do voo no Google Flights (botões "Reserve com a GOL/LATAM/Azul" e agências, com o preço;
    "Continuar" leva ao site de quem vende, com o voo já escolhido). É o mesmo parâmetro tfs que o Google gera ao
    clicar no voo (conferido em 02/12/2026). Sem o número do voo (ou com escala), cai na busca do dia."""
    import base64
    if v.link:
        return v.link
    if v.trechos and all(t.get("numero") and t.get("data") for t in v.trechos):
        trechos = v.trechos            # bilhete inteiro (com escala: todos os trechos, até o destino final)
    elif v.numero and not v.paradas and v.data:
        trechos = [{"de": v.de, "para": v.para, "data": v.data, "numero": v.numero}]
    else:
        return url_busca(v.de, v.para, v.data or DATA_IDA)
    escolhidos = b""
    for t in trechos:
        cia, num = t["numero"].split()
        escolhidos += _pb_txt(4, _pb_txt(1, t["de"]) + _pb_txt(2, t["data"]) + _pb_txt(3, t["para"])
                              + _pb_txt(5, cia) + _pb_txt(6, num))
    origem, destino, data = trechos[0]["de"], trechos[-1]["para"], trechos[0]["data"]
    trecho = (_pb_txt(2, data) + escolhidos + _pb_txt(13, _pb_num(1, 1) + _pb_txt(2, origem))
              + _pb_txt(14, _pb_num(1, 1) + _pb_txt(2, destino)))
    info = (_pb_num(1, 28) + _pb_num(2, 2) + _pb_txt(3, trecho) + _pb_num(8, 1) + _pb_num(9, 1) + _pb_num(14, 1)
            + _pb_txt(16, _pb_num(1, 2**64 - 1)) + _pb_num(19, 2))
    tfs = base64.urlsafe_b64encode(info).decode().rstrip("=")
    return f"{URL_GF}/booking?tfs={tfs}&hl=pt-BR&gl=BR&curr=BRL"


def buscar(origem: str, destino: str, data: str) -> list[Voo]:
    ultimo = ""
    for tentativa in range(3):
        try:
            r = requests.get(url_busca(origem, destino, data), headers=HEADERS, timeout=40)
            if r.status_code == 200 and "/sorry/" not in r.url:
                voos = extrair_voos(r.content.decode("utf-8", "replace"), data)
                if voos:
                    return voos
                ultimo = "página sem voos"
            else:
                ultimo = f"HTTP {r.status_code}"
        except requests.RequestException as e:
            ultimo = type(e).__name__
        time.sleep(10 * (tentativa + 1))
    raise RuntimeError(f"{origem}->{destino} {data}: {ultimo}")


def buscar_escala(chave: str) -> list[Voo]:
    """Uma cidade do "desça na escala": "ida|CWB" = Brasília -> Curitiba com o 1º pouso em SP; "volta|PMW" = SP ->
    Palmas com o 1º pouso em Brasília; "sk|ida|GRU" = Skiplagged Brasília -> Guarulhos (vêm também os diretos, para
    a taxa do dólar). Uma tentativa só (o rodízio relê depois); levanta RuntimeError se falhar."""
    if chave.startswith("sk|"):
        return buscar_skiplagged(chave)
    if chave.startswith("kw|"):
        return buscar_kiwi(chave)
    if chave.startswith("vp|"):
        return buscar_vaidepromo(chave)
    if chave.startswith("pp|"):
        return buscar_passagenspromo(chave)
    modo, cidade = chave.split("|")
    origem, data = (ORIGEM, DATA_IDA) if modo == "ida" else (DESTINO, DATA_VOLTA)
    try:
        r = requests.get(url_busca(origem, cidade, data), headers=HEADERS, timeout=25)
    except requests.RequestException as e:
        raise RuntimeError(f"{chave}: {type(e).__name__}") from None
    if r.status_code != 200 or "/sorry/" in r.url:
        raise RuntimeError(f"{chave}: HTTP {r.status_code}")
    its = extrair_itinerarios(r.content.decode("utf-8", "replace"))
    if its is None:
        raise RuntimeError(f"{chave}: página sem os dados dos voos")
    return desca_na_escala(its, volta=(modo == "volta"))


def buscar_skiplagged(chave: str) -> list[Voo]:
    _, modo, aero = chave.split("|")
    de, para, data = (ORIGEM, aero, DATA_IDA) if modo == "ida" else (aero, ORIGEM, DATA_VOLTA)
    q = [("from", de), ("to", para), ("depart", data), ("return", ""), ("fare_class", "economy"), ("format", "v3"),
         ("counts[adults]", "1"), ("counts[children]", "0")]
    try:
        r = requests.get(URL_SK + "?" + urlencode(q), timeout=20,
                         headers={**HEADERS, "Accept": "application/json", "Referer": "https://skiplagged.com/"})
        d = r.json()
    except (requests.RequestException, ValueError) as e:
        raise RuntimeError(f"{chave}: {type(e).__name__}") from None
    if r.status_code != 200 or not isinstance(d, dict) or "flights" not in d or "itineraries" not in d:
        raise RuntimeError(f"{chave}: HTTP {r.status_code} {str(d.get('message', ''))[:60] if isinstance(d, dict) else ''}")
    its = extrair_skiplagged(d)
    return desca_na_escala(its, volta=(modo == "volta")) + [v for v in its if v.paradas == 0]


def atualizar_escalas(tmp: dict, pausa: float = 1.5, orcamento_s: float | None = None) -> tuple[list[Voo], list[Voo]]:
    """Rodízio das cidades do "desça na escala": na 1ª leitura de cada execução busca todas; depois relê as
    ESCALA_POR_RODADA mais antigas. O resultado fica em logs/passagens_tmp.json (não vai para o git)."""
    cache = tmp.setdefault("escala", {})
    chaves = [f"ida|{c.strip()}" for c in ESCALA_IDA if c.strip()] + \
             [f"volta|{c.strip()}" for c in ESCALA_VOLTA if c.strip()]
    if SKIPLAGGED:
        chaves += [f"sk|{m}|{a}" for m in ("ida", "volta") for a in sorted(AEROPORTOS_SP)]
    if KIWI:
        chaves += [f"kw|{m}|{a}" for m in ("ida", "volta") for a in sorted(AEROPORTOS_SP)]
    if PASSAGENSPROMO:
        chaves += [f"pp|{m}" for m in ("ida", "volta")]

    def tentado(k: str) -> float:
        return (cache.get(k) or {}).get("tentado", (cache.get(k) or {}).get("t", 0))

    # Vai de Promo fora do rodízio (toda leitura), também pela última tentativa: com o tempo curto, as que ficaram
    # sem busca vêm primeiro na próxima leitura
    sempre = sorted((f"vp|{m}|{f}" for m in ("ida", "volta") for f in VAIDEPROMO), key=tentado)
    rodizio = [k for k in chaves if k in cache]
    # ordem pela última TENTATIVA (não pela hora do dado): uma busca que sempre falha não trava o rodízio
    fila = [k for k in chaves if k not in cache] or sorted(rodizio, key=tentado)[:ESCALA_POR_RODADA]
    chaves = sempre + chaves

    def ler(k: str) -> Exception | None:
        try:
            voos = [asdict(v) for v in buscar_escala(k)]
            cache[k] = {"t": time.time(), "tentado": time.time(), "voos": voos}
            return None
        except Exception as e:     # uma busca extra nunca derruba a leitura
            # o dado antigo continua (some sozinho depois de ESCALA_VALIDADE_H); sem dado, entra vazio e vencido
            print(f"[passagens] escala: {e if isinstance(e, RuntimeError) else f'{k}: {type(e).__name__} {e}'}")
            cache.setdefault(k, {"t": 0, "voos": []})["tentado"] = time.time()
            return e

    # teto de tempo: com um site lento, o resto da fila fica para a próxima leitura (a lista principal não atrasa).
    # A Vai de Promo usa no máximo metade; o rodízio tem sempre a outra metade (revisão de 06/12: um servidor da
    # Vai de Promo travado comia o teto inteiro e o rodízio parava)
    orcamento = ESCALA_ORCAMENTO_S if orcamento_s is None else orcamento_s
    inicio = time.monotonic()
    fora: set[str] = set()       # servidores da Vai de Promo que deram timeout/erro de conexão nesta leitura
    puladas = 0
    for k in sempre:
        if time.monotonic() > inicio + orcamento / 2 or host_vp(k) in fora:
            puladas += 1
            continue
        if isinstance(ler(k), HostFora):
            fora.add(host_vp(k))
        time.sleep(min(pausa, 0.3))          # servidores diferentes por fornecedor
    if puladas:
        print(f"[passagens] Vai de Promo: {puladas} buscas ficam para a próxima leitura"
              + (f" (fora do ar: {', '.join(sorted(fora))})" if fora else ""))
    limite_t = max(time.monotonic(), inicio + orcamento / 2) + orcamento / 2 if sempre else inicio + orcamento
    for n, k in enumerate(fila):
        if time.monotonic() > limite_t:
            print(f"[passagens] escala: tempo esgotado, {len(fila) - n} buscas ficam para a próxima leitura")
            break
        ler(k)
        time.sleep(pausa)
    ida, volta = [], []
    limite = time.time() - ESCALA_VALIDADE_H * 3600
    for k in chaves:
        item = cache.get(k)
        if not item or item["t"] < limite:
            continue
        (ida if "ida" in k.split("|")[:2] else volta).extend(Voo(**d) for d in item["voos"])
    return ida, volta


# ---------- mensagem ----------

def _rs(v: int) -> str:
    return "R$ " + f"{v:,}".replace(",", ".")


def _data_curta(iso: str) -> str:
    d = date.fromisoformat(iso)
    return f"{DIAS[d.weekday()]} {d.day:02d}/{d.month:02d}"


def _aero(sigla: str) -> str:
    return "VCP*" if sigla == "VCP" else sigla


def _link(v: Voo, rotulo: str = "🛒 comprar") -> str:
    return f'<a href="{html.escape(url_compra(v))}">{rotulo}</a>'


def _link_curto(v: Voo, rotulo: str) -> str:
    """Link para as combinações e rodapés: o da Kiwi com token tem ~1.300 caracteres e estouraria o limite de 4.000
    da mensagem; ali vai a busca do dia na Kiwi (~120). O link com token fica só nas linhas das listas."""
    if v.fonte == "kiwi":
        return f'<a href="{html.escape(url_kiwi(v.de, v.para, v.data or DATA_IDA))}">{rotulo}</a>'
    return _link(v, rotulo)


def _linha_voo(i: int, v: Voo, antes: dict[str, int]) -> str:
    parada = "" if v.paradas == 0 else f" · {v.paradas} parada{'s' if v.paradas > 1 else ''}"
    var = ""
    p0 = antes.get(v.chave)
    if p0 is not None and p0 != v.preco:
        var = f" {'🔻' if v.preco < p0 else '🔺'}era {_rs(p0)}"
    elif antes and p0 is None:
        var = " 🆕"
    return (f"{i}. <b>{_rs(v.preco)}</b> · {html.escape(v.cia)} · {v.saida}→{v.chegada} · "
            f"{_aero(v.de)}→{_aero(v.para)}{parada}{var}{_escala(v)} · {_link(v)}")


def _escala(v: Voo) -> str:
    """ · 🔀 bilhete até Curitiba, desça em VCP (direto R$ 1.822)"""
    if not v.bilhete_ate:
        google = f", Google {_rs(v.preco_direto)}" if v.preco_direto else ""
        if v.fonte == "kiwi":
            return " · 🥝 Kiwi.com" + (f" (Google {_rs(v.preco_direto)})" if v.preco_direto else "")
        if v.fonte == "vp":
            cartao = f", cartão {_rs(v.preco_cartao)}" if v.preco_cartao else ""
            return f" · 🏷️ Vai de Promo{' com milhas' if v.milhas else ''} (Pix{cartao}{google})"
        if v.fonte == "pp":
            return " · 🎫 Passagens Promo" + (f" (Google {_rs(v.preco_direto)})" if v.preco_direto else "")
        return ""
    direto = f" (direto {_rs(v.preco_direto)})" if v.preco_direto else ""
    cidade = CIDADES.get(v.bilhete_ate) or v.bilhete_nome or v.bilhete_ate
    sk = f" · ≈ Skiplagged US$ {v.preco_usd / 100:.0f}" if v.preco_usd else ""
    kw = " · 🥝 Kiwi.com" if v.fonte == "kiwi" else ""
    return f" · 🔀 bilhete até {html.escape(cidade)}, desça em {v.para}{direto}{sk}{kw}"


def _tag(v: Voo) -> str:
    """Marca curta para as combinações: 🔀 quando o trecho é um bilhete que segue para outra cidade."""
    return ("🔀" if v.bilhete_ate else "") + {"kiwi": "🥝", "vp": "🏷️", "pp": "🎫"}.get(v.fonte, "")


def _combos(ida: list[Voo], volta: list[Voo], so_sp: bool = False) -> list[tuple[int, Voo, Voo]]:
    def ok(v: Voo) -> bool:
        return not so_sp or "VCP" not in (v.de, v.para)
    cs = [(a.preco + b.preco, a, b) for a in ida if ok(a) for b in volta if ok(b)]
    return sorted(cs, key=lambda c: (c[0], c[1].saida, c[2].saida))


def _corta(s: str, limite: int = 3900) -> str:
    """Último recurso: corta numa quebra de linha (nunca no meio de uma tag ou de um link)."""
    return s if len(s) <= limite else s[:max(s.rfind("\n", 0, limite), 0)]


def _cabe(linhas: list[str], fixas_no_fim: int = 0, limite: int = 3900, minimo: int = 3) -> str:
    """O notificar corta em 4000 caracteres (contando o HTML dos links): tira linhas da lista até caber (ficam as
    `minimo` primeiras e as `fixas_no_fim` últimas)."""
    while len("\n".join(linhas)) > limite and len(linhas) > fixas_no_fim + minimo:
        del linhas[-fixas_no_fim - 1]
    return _corta("\n".join(linhas), limite)


def montar_mensagens(ida: list[Voo], volta: list[Voo], estado: dict) -> list[str]:
    """Três mensagens (o resumo com as combinações, a ida e a volta), cada uma com os links de compra."""
    antes = estado.get("enviado", {}).get("precos", {})
    antes_ida = {k[4:]: p for k, p in antes.items() if k.startswith("ida|")}
    antes_volta = {k[6:]: p for k, p in antes.items() if k.startswith("volta|")}
    ida_n = [v for v in ida if v.noite]
    volta_n = [v for v in volta if v.noite]
    L = [f"✈️ <b>Passagens Brasília ⇄ São Paulo</b>",
         f"Ida {_data_curta(DATA_IDA)} · volta {_data_curta(DATA_VOLTA)} · voos saindo a partir das {HORA_NOITE}h",
         ""]
    c = _combos(ida_n, volta_n)
    tail: list[str] = []
    na_1a: list[Voo] = [x for _, a, b in c[:MAX_COMBOS] for x in (a, b)]    # voos que a 1ª mensagem mostra
    if c:
        L.append("💰 <b>Ida + volta à noite (total por pessoa)</b>")
        for i, (tot, a, b) in enumerate(c[:MAX_COMBOS], 1):
            L.append(f"{i}. <b>{_rs(tot)}</b> = {html.escape(a.cia)} {a.saida} ({_aero(a.para)}){_tag(a)} "
                     f"{_link_curto(a, '🛒ida')} + {html.escape(b.cia)} {b.saida} ({_aero(b.de)}){_tag(b)} "
                     f"{_link_curto(b, '🛒volta')}")
        sp = _combos(ida_n, volta_n, so_sp=True)
        if sp and sp[0] != c[0]:
            tot, a, b = sp[0]
            na_1a += [a, b]
            tail.append(f"Só Guarulhos/Congonhas: <b>{_rs(tot)}</b> = {html.escape(a.cia)} {a.saida} ({a.para}){_tag(a)} "
                        f"{_link_curto(a, '🛒ida')} + {html.escape(b.cia)} {b.saida} ({b.de}){_tag(b)} "
                        f"{_link_curto(b, '🛒volta')}")
    else:
        L.append("Sem combinação de ida e volta à noite agora.")
    tail.append("")
    if any(v.bilhete_ate for v in ida_n[:MAX_LINHAS] + volta_n[:MAX_LINHAS]):
        tail.append("🔀 = bilhete para outra cidade com escala em SP (na volta, escala em Brasília): você desce na "
                    "escala e não pega o resto. Não é ilegal, mas as companhias não gostam: compre ida e volta em "
                    "reservas separadas (só ida), sem mala despachada e só com mochila que caiba sob o assento (mala "
                    "de mão mandada ao porão no portão segue até o destino final). A companhia pode mudar a rota "
                    "antes do voo: confira o app nas 72 h antes.")
    minimo = estado.get("minimo", {})
    if minimo:
        partes = [f"{k} {_rs(v['preco'])} ({v['quando']})" for k, v in minimo.items()]
        tail.append("📉 Menor já visto à noite: " + " · ".join(partes))
    tail.append("🛒 abre a página de reserva do voo no Google com quem vende e o preço; em \"Continuar\" você vai "
                "para o site da companhia (ou agência) com o voo já escolhido. Dá para comprar sem cadastro. Ida e "
                "volta são compras separadas."
                + (" Com 🏷️/🎫/🥝 o 🛒 abre o site da agência (Vai de Promo no Pix, Passagens Promo, Kiwi)."
                   if any(v.fonte for v in na_1a) else ""))
    tail.append("* VCP = Viracopos, em Campinas (cerca de 1h30 de SP). Preço da tarifa mais barata, 1 adulto, "
                "geralmente sem mala despachada.")
    tail.append(f"Atualizado {agora():%d/%m %H:%M} · confere a cada {INTERVALO_MIN} min")
    # com combinações, a nº 1 nunca sai (cabeçalho de 3 linhas + título 💰 + 1ª combinação)
    msgs = [_cabe(L + tail, fixas_no_fim=len(tail), minimo=5 if c else 3)]

    for titulo, data, todos, noite, ant, url in (
            ("🛫 <b>IDA", DATA_IDA, ida, ida_n, antes_ida, url_busca(ORIGEM, DESTINO, DATA_IDA)),
            ("🛬 <b>VOLTA", DATA_VOLTA, volta, volta_n, antes_volta, url_busca(DESTINO, ORIGEM, DATA_VOLTA))):
        M = [f"{titulo} {_data_curta(data)} à noite</b> (do mais barato ao mais caro)"]
        if not noite:
            M.append("nenhum voo a partir das %dh" % HORA_NOITE)
        linhas = [_linha_voo(i, v, ant) for i, v in enumerate(noite[:MAX_LINHAS], 1)]

        def rodape(mostrados: int) -> list[str]:
            """O rodapé depende de quantos voos couberam ("e mais N" e as notas 🥝/🏷️/🎫/≈ só dos que aparecem,
            contando a linha "Mais barata do dia")."""
            dia = todos[0] if todos and (not noite or todos[0].preco < noite[0].preco) else None
            vistos = noite[:mostrados] + ([dia] if dia else [])
            fim = []
            if len(noite) > mostrados:
                fim.append(f"… e mais {len(noite) - mostrados} voos mais caros")
            if any(v.fonte == "kiwi" for v in vistos):
                fim.append("🥝 = mais barato na Kiwi.com (agência) que no Google; o 🛒 abre a compra na Kiwi (se o "
                           "link expirar, procure o voo em kiwi.com).")
            if any(v.fonte == "vp" for v in vistos):
                fim.append("🏷️ = mais barato na Vai de Promo (agência brasileira, selo RA1000 no Reclame Aqui), "
                           "pagando no Pix; o 🛒 abre a busca do dia lá: escolha o mesmo voo e horário. O preço já "
                           "inclui a taxa de serviço da agência, que ela não devolve se você cancelar."
                           + (" \"Com milhas\" = a agência emite a passagem com milhas compradas; o voo é o mesmo."
                              if any(v.milhas for v in vistos if v.fonte == "vp") else ""))
            if any(v.fonte == "pp" for v in vistos):
                fim.append("🎫 = mais barato na Passagens Promo (agência da Oner Travel): o 🛒 abre a busca do dia "
                           "lá. Se comprar, prefira o cartão de crédito e confira o localizador no site da companhia.")
            if any(v.preco_usd for v in vistos):
                fim.append("≈ = achado no Skiplagged (preço em dólar, convertido pela cotação dos voos que aparecem "
                           "nos dois sites); o valor exato em reais aparece no 🛒.")
            if dia:
                fim.append(f"Mais barata do dia, qualquer horário: {_rs(dia.preco)} · {html.escape(dia.cia)} · "
                           f"{dia.saida}→{dia.chegada} · {_aero(dia.de)}→{_aero(dia.para)}{_escala(dia)} · "
                           f"{_link_curto(dia, '🛒 comprar')}")
            fim.append(f'<a href="{html.escape(url)}">ver todos os voos do dia no Google Flights</a>')
            return fim

        mostrados = len(linhas)
        while mostrados > 1 and len("\n".join(M + linhas[:mostrados] + rodape(mostrados))) > 3900:
            mostrados -= 1
        msgs.append(_corta("\n".join(M + linhas[:mostrados] + rodape(mostrados))))
    return msgs


# ---------- estado ----------

def _ler(arq: Path) -> dict:
    try:
        return json.loads(arq.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _gravar(arq: Path, dados: dict) -> None:
    arq.parent.mkdir(parents=True, exist_ok=True)
    novo = json.dumps(dados, ensure_ascii=False, indent=1, sort_keys=True) + "\n"
    if not arq.exists() or arq.read_text(encoding="utf-8") != novo:
        arq.write_text(novo, encoding="utf-8")


def assinatura(ida: list[Voo], volta: list[Voo], dolar: bool = False) -> dict[str, int | str]:
    """Preços que importam para a mensagem: os voos da noite listados e o mais barato do dia de cada trecho.
    dolar=True: o que decide o aviso; o bilhete do Skiplagged entra pelo valor em dólar ("US25000"), para a taxa
    estimada do dólar mudar sozinha sem gerar aviso. dolar=False: em reais, para o "era R$" da mensagem."""
    out: dict[str, int | str] = {}
    for nome, voos in (("ida", ida), ("volta", volta)):
        for v in [v for v in voos if v.noite][:MAX_LINHAS] + voos[:1]:
            out[f"{nome}|{v.chave}"] = f"US{v.preco_usd}" if dolar and v.preco_usd else v.preco
    return out


def _atualizar_minimo(estado: dict, ida: list[Voo], volta: list[Voo]) -> None:
    minimo = estado.setdefault("minimo", {})
    for nome, voos in (("ida", ida), ("volta", volta)):
        noite = [v for v in voos if v.noite and not v.preco_usd]    # preço aproximado (≈) não vira recorde
        if noite and (nome not in minimo or noite[0].preco < minimo[nome]["preco"]):
            minimo[nome] = {"preco": noite[0].preco, "quando": f"{agora():%d/%m %H:%M}",
                            "voo": f"{noite[0].cia} {noite[0].saida}"}


def rodar(forcar: bool = False) -> int:
    hoje = agora().date()
    estado = _ler(ARQ_ESTADO)
    if hoje > date.fromisoformat(DATA_IDA):
        if not estado.get("encerrado"):
            notificar.enviar("✈️ Monitor de passagens Brasília ⇄ São Paulo encerrado: a data da ida já passou.")
            estado["encerrado"] = True
            _gravar(ARQ_ESTADO, estado)
        print("[passagens] período encerrado")
        return 3

    tmp = _ler(ARQ_TEMP)
    try:
        ida = buscar(ORIGEM, DESTINO, DATA_IDA)
        time.sleep(3)
        volta = buscar(DESTINO, ORIGEM, DATA_VOLTA)
    except RuntimeError as e:
        tmp["falhas"] = tmp.get("falhas", 0) + 1
        print(f"[passagens] falha na busca ({tmp['falhas']} seguidas): {e}")
        if tmp["falhas"] == 6:   # ~30 min sem conseguir ler: avisa uma vez
            notificar.enviar(f"⚠️ Monitor de passagens: o Google Flights não responde há {tmp['falhas']} leituras "
                             f"seguidas ({html.escape(str(e))}). Continuo tentando.", silencioso=True)
        _gravar(ARQ_TEMP, tmp)
        return 1
    tmp["falhas"] = 0
    esc_ida, esc_volta = atualizar_escalas(tmp)
    taxa = taxa_dolar(ida + volta, esc_ida + esc_volta)
    td = estado.get("taxa_dolar") or {}
    guardada = td.get("valor")
    if taxa and guardada and abs(taxa / guardada - 1) <= 0.01:
        td.pop("candidata", None)
    elif taxa:
        # troca só se mudar mais de 1% e a nova taxa se repetir na leitura seguinte (um cache velho de um lado não
        # muda a taxa sozinho); fica no estado (não no temporário) para a próxima execução começar com a mesma taxa
        cand = td.get("candidata")
        if not guardada or (cand and abs(taxa / cand - 1) <= 0.01):
            td = {"valor": taxa, "desde": f"{agora():%d/%m %H:%M}"}
            print(f"[passagens] taxa do dólar (Skiplagged): {guardada} -> {taxa}")
        else:
            td["candidata"] = taxa
    if td:
        estado["taxa_dolar"] = td
    taxa = td.get("valor")
    esc_ida, esc_volta = em_reais(esc_ida, taxa), em_reais(esc_volta, taxa)
    _gravar(ARQ_TEMP, tmp)
    ida, volta = juntar(ida, esc_ida), juntar(volta, esc_volta)

    print(f"[passagens] ida: {len(ida)} voos (noite {sum(v.noite for v in ida)}, com escala mais barata "
          f"{sum(bool(v.bilhete_ate) for v in ida)}, Vai de Promo {sum(v.fonte == 'vp' for v in ida)}), mais barato "
          f"{ida[0].preco}; volta: {len(volta)} voos (noite {sum(v.noite for v in volta)}, com escala mais barata "
          f"{sum(bool(v.bilhete_ate) for v in volta)}, Vai de Promo {sum(v.fonte == 'vp' for v in volta)}), "
          f"mais barato {volta[0].preco}")
    _atualizar_minimo(estado, ida, volta)
    sig = assinatura(ida, volta)                  # em reais: o "era R$" da próxima mensagem
    cmp = assinatura(ida, volta, dolar=True)      # o que decide o aviso
    env = estado.get("enviado") or {}
    enviado = env.get("cmp", env.get("precos"))
    pend = estado.get("pendente") or {}
    # confirmação POR VOO: vale a mudança que se repetiu na leitura anterior, mesmo que outro voo tenha oscilado
    confirmadas = {k for k in set(cmp) | set(enviado or {}) if cmp.get(k) == pend.get(k)}
    mudou = enviado is not None and cmp != enviado
    confirmado = enviado is not None and any(cmp.get(k) != enviado.get(k) for k in confirmadas)
    estado["pendente"] = cmp
    if forcar or enviado is None or confirmado:
        msgs = montar_mensagens(ida, volta, estado)
        ok = notificar.enviar(msgs[0])
        for m in msgs[1:]:
            ok = notificar.enviar(m, silencioso=True) and ok
        if ok or not config.TELEGRAM_BOT_TOKEN:
            estado["enviado"] = {"precos": sig, "cmp": cmp, "quando": agora().isoformat(timespec="seconds"),
                                 "ida": [asdict(v) for v in ida], "volta": [asdict(v) for v in volta]}
            print("[passagens] lista enviada" + (" pelo Telegram" if config.TELEGRAM_BOT_TOKEN else " (só no console)"))
    elif mudou:
        print("[passagens] preços mudaram; confirmo na próxima leitura antes de avisar")
    _gravar(ARQ_ESTADO, estado)
    return 0


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--forcar", action="store_true", help="envia a lista agora, mesmo sem mudança")
    a = ap.parse_args()
    sys.exit(rodar(forcar=a.forcar))


if __name__ == "__main__":
    main()
