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
MAX_LINHAS = int(_env("PASSAGENS_MAX_LINHAS", "10"))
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


def extrair_voos(pagina: str) -> list[Voo]:
    """Lê os voos dos aria-labels da página do Google Flights; repetidos ficam com o menor preço."""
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
                duracao=r["dur"].strip())
        if v.chave not in voos or v.preco < voos[v.chave].preco:
            voos[v.chave] = v
    return sorted(voos.values(), key=lambda v: (v.preco, v.saida))


def url_busca(origem: str, destino: str, data: str) -> str:
    return URL_GF + "?" + urlencode({"q": f"Flights to {destino} from {origem} on {data} oneway",
                                     "curr": "BRL", "hl": "pt-BR", "gl": "BR"})


def buscar(origem: str, destino: str, data: str) -> list[Voo]:
    ultimo = ""
    for tentativa in range(3):
        try:
            r = requests.get(url_busca(origem, destino, data), headers=HEADERS, timeout=40)
            if r.status_code == 200 and "/sorry/" not in r.url:
                voos = extrair_voos(r.content.decode("utf-8", "replace"))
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


def _linha_voo(i: int, v: Voo, antes: dict[str, int]) -> str:
    parada = "" if v.paradas == 0 else f" · {v.paradas} parada{'s' if v.paradas > 1 else ''}"
    var = ""
    p0 = antes.get(v.chave)
    if p0 is not None and p0 != v.preco:
        var = f" {'🔻' if v.preco < p0 else '🔺'}era {_rs(p0)}"
    elif antes and p0 is None:
        var = " 🆕"
    return (f"{i}. <b>{_rs(v.preco)}</b> · {html.escape(v.cia)} · {v.saida}→{v.chegada} · "
            f"{_aero(v.de)}→{_aero(v.para)}{parada}{var}")


def _combos(ida: list[Voo], volta: list[Voo], so_sp: bool = False) -> list[tuple[int, Voo, Voo]]:
    def ok(v: Voo) -> bool:
        return not so_sp or "VCP" not in (v.de, v.para)
    cs = [(a.preco + b.preco, a, b) for a in ida if ok(a) for b in volta if ok(b)]
    return sorted(cs, key=lambda c: (c[0], c[1].saida, c[2].saida))


def montar_mensagem(ida: list[Voo], volta: list[Voo], estado: dict) -> str:
    antes = estado.get("enviado", {}).get("precos", {})
    antes_ida = {k[4:]: p for k, p in antes.items() if k.startswith("ida|")}
    antes_volta = {k[6:]: p for k, p in antes.items() if k.startswith("volta|")}
    ida_n = [v for v in ida if v.noite]
    volta_n = [v for v in volta if v.noite]
    L = [f"✈️ <b>Passagens Brasília ⇄ São Paulo</b>",
         f"Ida {_data_curta(DATA_IDA)} · volta {_data_curta(DATA_VOLTA)} · voos saindo a partir das {HORA_NOITE}h",
         ""]
    c = _combos(ida_n, volta_n)
    if c:
        L.append("💰 <b>Ida + volta à noite (total por pessoa)</b>")
        for i, (tot, a, b) in enumerate(c[:MAX_COMBOS], 1):
            L.append(f"{i}. <b>{_rs(tot)}</b> = {html.escape(a.cia)} {a.saida} ({_aero(a.para)}) + "
                     f"{html.escape(b.cia)} {b.saida} ({_aero(b.de)})")
        sp = _combos(ida_n, volta_n, so_sp=True)
        if sp and sp[0] != c[0]:
            tot, a, b = sp[0]
            L.append(f"Só Guarulhos/Congonhas: <b>{_rs(tot)}</b> = {html.escape(a.cia)} {a.saida} ({a.para}) + "
                     f"{html.escape(b.cia)} {b.saida} ({b.de})")
        L.append("")
    for titulo, data, todos, noite, ant, url in (
            ("🛫 <b>IDA", DATA_IDA, ida, ida_n, antes_ida, url_busca(ORIGEM, DESTINO, DATA_IDA)),
            ("🛬 <b>VOLTA", DATA_VOLTA, volta, volta_n, antes_volta, url_busca(DESTINO, ORIGEM, DATA_VOLTA))):
        L.append(f"{titulo} {_data_curta(data)} à noite</b> (do mais barato ao mais caro)")
        if not noite:
            L.append("nenhum voo a partir das %dh" % HORA_NOITE)
        for i, v in enumerate(noite[:MAX_LINHAS], 1):
            L.append(_linha_voo(i, v, ant))
        if len(noite) > MAX_LINHAS:
            L.append(f"… e mais {len(noite) - MAX_LINHAS} voos mais caros")
        if todos and (not noite or todos[0].preco < noite[0].preco):
            v = todos[0]
            L.append(f"Mais barata do dia, qualquer horário: {_rs(v.preco)} · {html.escape(v.cia)} · "
                     f"{v.saida}→{v.chegada} · {_aero(v.de)}→{_aero(v.para)}")
        L.append(f'<a href="{html.escape(url)}">ver no Google Flights</a>')
        L.append("")
    minimo = estado.get("minimo", {})
    if minimo:
        partes = [f"{k} {_rs(v['preco'])} ({v['quando']})" for k, v in minimo.items()]
        L.append("📉 Menor já visto à noite: " + " · ".join(partes))
    L.append("* VCP = Viracopos, em Campinas (cerca de 1h30 de SP). Preço da tarifa mais barata, 1 adulto, "
             "geralmente sem mala despachada.")
    L.append(f"Atualizado {agora():%d/%m %H:%M} · confere a cada {INTERVALO_MIN} min")
    return "\n".join(L)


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
        texto = montar_mensagem(ida, volta, estado)
        if notificar.enviar(texto) or not config.TELEGRAM_BOT_TOKEN:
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
