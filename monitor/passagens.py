"""Monitor de passagens aéreas (pedido de 02/12/2026): Brasília -> São Paulo, ida 18/12 e volta 20/12, de preferência à
noite, qualquer companhia. Fonte: Google Flights (a página pública já vem com a lista de voos de LATAM, GOL e Azul,
cada um com preço, horário e aeroporto no aria-label). Roda só na nuvem (.github/workflows/passagens.yml), em laço.

Manda pelo Telegram a lista organizada (do mais barato ao mais caro) na primeira leitura e depois só quando os preços
mudam. A mudança precisa aparecer em 2 leituras seguidas, para não mandar mensagem por oscilação momentânea da busca.
O estado (o que já foi enviado e o menor preço já visto) fica em docs/data/passagens.json.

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
from dataclasses import asdict, dataclass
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
    if not v.numero or v.paradas or not v.data:
        return url_busca(v.de, v.para, v.data or DATA_IDA)
    import base64
    cia, num = v.numero.split()
    escolhido = _pb_txt(1, v.de) + _pb_txt(2, v.data) + _pb_txt(3, v.para) + _pb_txt(5, cia) + _pb_txt(6, num)
    trecho = (_pb_txt(2, v.data) + _pb_txt(4, escolhido) + _pb_txt(13, _pb_num(1, 1) + _pb_txt(2, v.de))
              + _pb_txt(14, _pb_num(1, 1) + _pb_txt(2, v.para)))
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
            f"{_aero(v.de)}→{_aero(v.para)}{parada}{var} · {_link(v)}")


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
            L.append(f"{i}. <b>{_rs(tot)}</b> = {html.escape(a.cia)} {a.saida} ({_aero(a.para)}) {_link(a, '🛒ida')}"
                     f" + {html.escape(b.cia)} {b.saida} ({_aero(b.de)}) {_link(b, '🛒volta')}")
        sp = _combos(ida_n, volta_n, so_sp=True)
        if sp and sp[0] != c[0]:
            tot, a, b = sp[0]
            tail.append(f"Só Guarulhos/Congonhas: <b>{_rs(tot)}</b> = {html.escape(a.cia)} {a.saida} ({a.para}) "
                        f"{_link(a, '🛒ida')} + {html.escape(b.cia)} {b.saida} ({b.de}) {_link(b, '🛒volta')}")
    else:
        L.append("Sem combinação de ida e volta à noite agora.")
    tail.append("")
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
    if tmp.get("falhas"):
        tmp["falhas"] = 0
        _gravar(ARQ_TEMP, tmp)

    print(f"[passagens] ida: {len(ida)} voos (noite {sum(v.noite for v in ida)}), mais barato {ida[0].preco}; "
          f"volta: {len(volta)} voos (noite {sum(v.noite for v in volta)}), mais barato {volta[0].preco}")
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
