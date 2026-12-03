"""Monitor de passagens aéreas (pedido de 02/12/2026): Brasília -> São Paulo, ida 18/12 e volta 20/12, de preferência à
noite, qualquer companhia. Fonte: Google Flights (a página pública já vem com a lista de voos de LATAM, GOL e Azul,
cada um com preço, horário e aeroporto no aria-label). Roda só na nuvem (.github/workflows/passagens.yml), em laço.

Manda pelo Telegram a lista organizada (do mais barato ao mais caro) na primeira leitura e depois só quando os preços
mudam. A mudança precisa aparecer em 2 leituras seguidas, para não mandar mensagem por oscilação momentânea da busca.
O estado (o que já foi enviado e o menor preço já visto) fica em docs/data/passagens.json.

"Desça na escala" (pedido de 03/12/2026): também lista bilhetes para outras cidades cujo 1º pouso é em SP (na volta,
em Brasília), quando saem mais baratos que o mesmo voo comprado direto. Fontes: Google Flights (buscas para as cidades
de ESCALA_IDA/_VOLTA) e Skiplagged (API pública do site, em dólar), em rodízio.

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
ESCALA_VALIDADE_H = 3          # resultado de escala mais velho que isso não entra na lista


def _hm(x) -> str:
    """[20,45] -> "20:45"; o Google omite zeros: [19] = 19:00, [null,50] = 00:50."""
    x = x or []
    h = x[0] if len(x) > 0 and x[0] else 0
    m = x[1] if len(x) > 1 and x[1] else 0
    return f"{h:02d}:{m:02d}"


def _data(x) -> str:
    return f"{x[0]:04d}-{x[1]:02d}-{x[2]:02d}" if x and len(x) >= 3 else ""


def extrair_itinerarios(pagina: str) -> list[Voo]:
    """Todos os itinerários (diretos e com escala) dos dados estruturados da página (bloco ds:1): companhia, trechos
    com aeroportos, horários e número do voo, e o preço. Lista vazia se o bloco não vier."""
    m = re.search(r"AF_initDataCallback\(\{key: 'ds:1', hash: '\d+', data:(.*?), sideChannel: \{\}\}\);</script>",
                  pagina, re.S)
    if not m:
        return []
    try:
        dados = json.loads(m.group(1))
    except ValueError:
        return []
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
    if not r:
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
            direto = atual.preco if atual is not None and not atual.bilhete_ate else \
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
    modo, cidade = chave.split("|")
    origem, data = (ORIGEM, DATA_IDA) if modo == "ida" else (DESTINO, DATA_VOLTA)
    try:
        r = requests.get(url_busca(origem, cidade, data), headers=HEADERS, timeout=40)
    except requests.RequestException as e:
        raise RuntimeError(f"{chave}: {type(e).__name__}") from None
    if r.status_code != 200 or "/sorry/" in r.url:
        raise RuntimeError(f"{chave}: HTTP {r.status_code}")
    return desca_na_escala(extrair_itinerarios(r.content.decode("utf-8", "replace")), volta=(modo == "volta"))


def buscar_skiplagged(chave: str) -> list[Voo]:
    _, modo, aero = chave.split("|")
    de, para, data = (ORIGEM, aero, DATA_IDA) if modo == "ida" else (aero, ORIGEM, DATA_VOLTA)
    q = [("from", de), ("to", para), ("depart", data), ("return", ""), ("fare_class", "economy"), ("format", "v3"),
         ("counts[adults]", "1"), ("counts[children]", "0")]
    try:
        r = requests.get(URL_SK + "?" + urlencode(q), timeout=40,
                         headers={**HEADERS, "Accept": "application/json", "Referer": "https://skiplagged.com/"})
        d = r.json()
    except (requests.RequestException, ValueError) as e:
        raise RuntimeError(f"{chave}: {type(e).__name__}") from None
    if r.status_code != 200 or not isinstance(d, dict) or "flights" not in d:
        raise RuntimeError(f"{chave}: HTTP {r.status_code} {str(d.get('message', ''))[:60] if isinstance(d, dict) else ''}")
    its = extrair_skiplagged(d)
    return desca_na_escala(its, volta=(modo == "volta")) + [v for v in its if v.paradas == 0]


def atualizar_escalas(tmp: dict, pausa: float = 1.5) -> tuple[list[Voo], list[Voo]]:
    """Rodízio das cidades do "desça na escala": na 1ª leitura de cada execução busca todas; depois relê as
    ESCALA_POR_RODADA mais antigas. O resultado fica em logs/passagens_tmp.json (não vai para o git)."""
    cache = tmp.setdefault("escala", {})
    chaves = [f"ida|{c.strip()}" for c in ESCALA_IDA if c.strip()] + \
             [f"volta|{c.strip()}" for c in ESCALA_VOLTA if c.strip()]
    if SKIPLAGGED:
        chaves += [f"sk|{m}|{a}" for m in ("ida", "volta") for a in sorted(AEROPORTOS_SP)]
    faltam = [k for k in chaves if k not in cache]
    fila = faltam or sorted(chaves, key=lambda k: cache[k]["t"])[:ESCALA_POR_RODADA]
    for k in fila:
        try:
            cache[k] = {"t": time.time(), "voos": [asdict(v) for v in buscar_escala(k)]}
        except RuntimeError as e:
            # o dado antigo continua (some sozinho depois de ESCALA_VALIDADE_H); cidade sem dado entra no rodízio vazia
            print(f"[passagens] escala: {e}")
            cache.setdefault(k, {"t": time.time(), "voos": []})
        time.sleep(pausa)
    ida, volta = [], []
    limite = time.time() - ESCALA_VALIDADE_H * 3600
    for k in chaves:
        item = cache.get(k)
        if not item or item["t"] < limite:
            continue
        (ida if k.startswith(("ida|", "sk|ida|")) else volta).extend(Voo(**d) for d in item["voos"])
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
        return ""
    direto = f" (direto {_rs(v.preco_direto)})" if v.preco_direto else ""
    cidade = CIDADES.get(v.bilhete_ate) or v.bilhete_nome or v.bilhete_ate
    sk = f" · ≈ Skiplagged US$ {v.preco_usd / 100:.0f}" if v.preco_usd else ""
    return f" · 🔀 bilhete até {html.escape(cidade)}, desça em {v.para}{direto}{sk}"


def _tag(v: Voo) -> str:
    """Marca curta para as combinações: 🔀 quando o trecho é um bilhete que segue para outra cidade."""
    return "🔀" if v.bilhete_ate else ""


def _combos(ida: list[Voo], volta: list[Voo], so_sp: bool = False) -> list[tuple[int, Voo, Voo]]:
    def ok(v: Voo) -> bool:
        return not so_sp or "VCP" not in (v.de, v.para)
    cs = [(a.preco + b.preco, a, b) for a in ida if ok(a) for b in volta if ok(b)]
    return sorted(cs, key=lambda c: (c[0], c[1].saida, c[2].saida))


def _cabe(linhas: list[str], fixas_no_fim: int = 0, limite: int = 3900) -> str:
    """O notificar corta em 4000 caracteres (contando o HTML dos links): tira linhas da lista até caber."""
    while len("\n".join(linhas)) > limite and len(linhas) > fixas_no_fim + 3:
        del linhas[-fixas_no_fim - 1]
    return "\n".join(linhas)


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
    if c:
        L.append("💰 <b>Ida + volta à noite (total por pessoa)</b>")
        for i, (tot, a, b) in enumerate(c[:MAX_COMBOS], 1):
            L.append(f"{i}. <b>{_rs(tot)}</b> = {html.escape(a.cia)} {a.saida} ({_aero(a.para)}){_tag(a)} "
                     f"{_link(a, '🛒ida')} + {html.escape(b.cia)} {b.saida} ({_aero(b.de)}){_tag(b)} "
                     f"{_link(b, '🛒volta')}")
        sp = _combos(ida_n, volta_n, so_sp=True)
        if sp and sp[0] != c[0]:
            tot, a, b = sp[0]
            tail.append(f"Só Guarulhos/Congonhas: <b>{_rs(tot)}</b> = {html.escape(a.cia)} {a.saida} ({a.para}){_tag(a)} "
                        f"{_link(a, '🛒ida')} + {html.escape(b.cia)} {b.saida} ({b.de}){_tag(b)} "
                        f"{_link(b, '🛒volta')}")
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
                "volta são compras separadas.")
    tail.append("* VCP = Viracopos, em Campinas (cerca de 1h30 de SP). Preço da tarifa mais barata, 1 adulto, "
                "geralmente sem mala despachada.")
    tail.append(f"Atualizado {agora():%d/%m %H:%M} · confere a cada {INTERVALO_MIN} min")
    msgs = [_cabe(L + tail, fixas_no_fim=len(tail))]

    for titulo, data, todos, noite, ant, url in (
            ("🛫 <b>IDA", DATA_IDA, ida, ida_n, antes_ida, url_busca(ORIGEM, DESTINO, DATA_IDA)),
            ("🛬 <b>VOLTA", DATA_VOLTA, volta, volta_n, antes_volta, url_busca(DESTINO, ORIGEM, DATA_VOLTA))):
        M = [f"{titulo} {_data_curta(data)} à noite</b> (do mais barato ao mais caro)"]
        if not noite:
            M.append("nenhum voo a partir das %dh" % HORA_NOITE)
        for i, v in enumerate(noite[:MAX_LINHAS], 1):
            M.append(_linha_voo(i, v, ant))
        fim = []
        if len(noite) > MAX_LINHAS:
            fim.append(f"… e mais {len(noite) - MAX_LINHAS} voos mais caros")
        if any(v.preco_usd for v in noite[:MAX_LINHAS]):
            fim.append("≈ = achado no Skiplagged (preço em dólar, convertido pela cotação dos voos que aparecem nos "
                       "dois sites); o valor exato em reais aparece no 🛒.")
        if todos and (not noite or todos[0].preco < noite[0].preco):
            v = todos[0]
            fim.append(f"Mais barata do dia, qualquer horário: {_rs(v.preco)} · {html.escape(v.cia)} · "
                       f"{v.saida}→{v.chegada} · {_aero(v.de)}→{_aero(v.para)} · {_link(v)}")
        fim.append(f'<a href="{html.escape(url)}">ver todos os voos do dia no Google Flights</a>')
        msgs.append(_cabe(M + fim, fixas_no_fim=len(fim)))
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


def assinatura(ida: list[Voo], volta: list[Voo]) -> dict[str, int]:
    """Preços que importam para a mensagem: os voos da noite listados e o mais barato do dia de cada trecho."""
    out: dict[str, int] = {}
    for nome, voos in (("ida", ida), ("volta", volta)):
        for v in [v for v in voos if v.noite][:MAX_LINHAS] + voos[:1]:
            out[f"{nome}|{v.chave}"] = v.preco
    return out


def _atualizar_minimo(estado: dict, ida: list[Voo], volta: list[Voo]) -> None:
    minimo = estado.setdefault("minimo", {})
    for nome, voos in (("ida", ida), ("volta", volta)):
        noite = [v for v in voos if v.noite]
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
    if taxa and (not tmp.get("taxa") or abs(taxa / tmp["taxa"] - 1) > 0.01):
        tmp["taxa"] = taxa      # só troca se mudar mais de 1%, para o preço convertido não oscilar a cada leitura
    esc_ida, esc_volta = em_reais(esc_ida, tmp.get("taxa")), em_reais(esc_volta, tmp.get("taxa"))
    _gravar(ARQ_TEMP, tmp)
    ida, volta = juntar(ida, esc_ida), juntar(volta, esc_volta)

    print(f"[passagens] ida: {len(ida)} voos (noite {sum(v.noite for v in ida)}, com escala mais barata "
          f"{sum(bool(v.bilhete_ate) for v in ida)}), mais barato {ida[0].preco}; volta: {len(volta)} voos (noite "
          f"{sum(v.noite for v in volta)}, com escala mais barata {sum(bool(v.bilhete_ate) for v in volta)}), "
          f"mais barato {volta[0].preco}")
    _atualizar_minimo(estado, ida, volta)
    sig = assinatura(ida, volta)
    enviado = estado.get("enviado", {}).get("precos")
    mudou = sig != enviado
    confirmado = sig == estado.get("pendente")  # mesma mudança na leitura anterior
    if forcar or enviado is None or (mudou and confirmado):
        msgs = montar_mensagens(ida, volta, estado)
        ok = notificar.enviar(msgs[0])
        for m in msgs[1:]:
            ok = notificar.enviar(m, silencioso=True) and ok
        if ok or not config.TELEGRAM_BOT_TOKEN:
            estado["enviado"] = {"precos": sig, "quando": agora().isoformat(timespec="seconds"),
                                 "ida": [asdict(v) for v in ida], "volta": [asdict(v) for v in volta]}
            estado.pop("pendente", None)
            print("[passagens] lista enviada" + (" pelo Telegram" if config.TELEGRAM_BOT_TOKEN else " (só no console)"))
    elif mudou:
        estado["pendente"] = sig
        print("[passagens] preços mudaram; confirmo na próxima leitura antes de avisar")
    else:
        estado.pop("pendente", None)
    _gravar(ARQ_ESTADO, estado)
    return 0


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--forcar", action="store_true", help="envia a lista agora, mesmo sem mudança")
    a = ap.parse_args()
    sys.exit(rodar(forcar=a.forcar))


if __name__ == "__main__":
    main()
