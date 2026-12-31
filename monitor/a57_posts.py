"""Lê a oferta do Galaxy A57 numa postagem livre (canais públicos do Telegram). Só usa o texto; não acessa a internet.

Existe à parte de util.preco_postagem (feito para as TVs) porque as postagens do A57 têm outras armadilhas, vistas em
650 postagens reais de nov/dez de 2026: "só o relógio custa R$ 1.500", "já esteve R$ 1.798,99", listas com vários
celulares, preço sem "R$", "R$ 155400" (sem a vírgula) e "R$ 2. 077 ,00" (negrito partido em pedaços).

extrai_todas(texto) -> uma oferta por versão citada: {titulo, capacidade: 128 | 256 | None, combo: [...], pix, cartao,
parcelas, sem_juros, cupom, condicao, pix_escrito}
  pix          preço à vista (ou o preço único da postagem)
  pix_escrito  True quando a postagem diz que esse preço é no Pix/à vista; False = forma de pagamento não informada
  cartao       TOTAL no cartão (n x parcela, ou "R$ X em até Nx")
  sem_juros    True quando o texto diz, ou quando n x parcela == total escrito; None quando não dá para saber
"""

from __future__ import annotations

import re

from .util import _NAO_E_CUPOM, cupom_no_texto, sem_acentos

PISO, TETO = 900.0, 7000.0
_INVIS = re.compile("[\u200b-\u200f\u2060-\u2064\ufeff\u00ad]")
_URL = re.compile(r"https?://\S+|\b[\w-]+(?:\.[\w-]+)+/\S+")
_A57 = re.compile(r"(?<![a-z0-9])a\s?57(?![0-9])", re.I)
_NUM = r"(\d{1,3}(?:\.\d{3})+(?:,\d{1,2})?|\d+(?:[.,]\d{1,2})?)(?!\d)"
_VALOR = re.compile(r"r\$\s*" + _NUM)
_SEM_CIFRAO = re.compile(r"\bpor\s+" + _NUM + r"(?=\s*(?:reais|no\s+pix|a\s+vista|em\s+(?:ate\s+)?\d{1,2}\s*x))")
_ACESSORIO = re.compile(r"\b(?:capas?|capinhas?|case|pelicula|hidrogel|carregador|cabo|display|frontal|bateria\s+para|vidro|"
                        r"suporte|pulseira|protetor)\b")
_COMPARACAO = re.compile(r"\b(?:ja\s+esteve|preco\s+comum|separad[oa]s?|avuls[oa]|so\s+o\s+(?:relogio|smart\s?watch|watch|fone|"
                         r"celular)|custa(?:m|ndo)?|vale(?:u|m)?\s+(?:uns\s+)?r\$|em\s+media|estaria\s+saindo|economia|"
                         r"considerando|historico|estava|antes|media\s+de)\b")
_COMBO = [("Watch Ultra2", r"watch\s?ultra\s?2?"), ("Watch9", r"watch\s?9"), ("Watch8", r"watch\s?8"), ("Fit3", r"\bfit\s?3"),
          ("Buds Core", r"buds\s?core"), ("Buds", r"\bbuds\b"), ("relogio", r"\b(?:smart\s?watch|galaxy\s+watch|smartband)\b"),
          ("fone", r"\bfone\b")]
_PARC = re.compile(r"(\d{1,2})\s*x\s*(?:sem\s+juros\s*)?(?:de\s*)?r\$\s*" + _NUM)
_TOTAL_NX = re.compile(r"r\$\s*" + _NUM + r"\s*(?:\(\s*)?(?:no\s+cartao\s+)?(?:parcelado\s+)?(?:em\s+)?(?:ate\s+)?(\d{1,2})\s*x\b")
_CONDICAO = [("plano de troca", r"plano\s+de\s+troca|na\s+troca"), ("cartao Mercado Pago", r"cart(?:ao|ões|oes)\s+mercado\s+pago"),
             ("cupom pelo WhatsApp", r"\bzap\b|whatsapp\s+(?:do\s+)?magalu"), ("so no app", r"\bapp\b.{0,20}\bmagalu|valida\s+no\s+app"),
             ("primeira compra", r"primeira\s+compra"), ("conta nova", r"contas?\s+novas?")]


def _num(s):
    if re.fullmatch(r"\d{5,}", s):            # "R$ 155400" = 1.554,00 sem a virgula
        v = float(s) / 100
        return v if PISO <= v <= TETO else float(s)
    if re.fullmatch(r"\d+\.\d{1,2}", s):
        return float(s)
    return float(s.replace(".", "").replace(",", "."))


def cupom(texto):
    """Codigo do cupom; aceita tambem "Cupom: OFERTAS" (codigo real do ML em 08/12, que o util descarta como palavra comum)."""
    t = _INVIS.sub("", texto or "")           # com as URLs: sem elas a linha termina em ":" e o "COMPRE" de baixo vira cupom
    c = cupom_no_texto(t)
    if not c:
        for m in re.finditer(r"cupo(?:m|ns)\s*:\s*([A-Z0-9]{5,20})\b", t, re.I):
            if m.group(1).isupper() and m.group(1) not in _NAO_E_CUPOM - {"OFERTAS"}:
                return m.group(1)
    return c


def limpa(texto):
    t = _INVIS.sub("", texto or "").replace("\xa0", " ")
    t = _URL.sub(" ", t)                      # "tecno.click/a57" nao e o celular
    t = re.sub(r"(R\$\s*\d+)\s*\.\s*(\d{3})\b", r"\1.\2", t)      # "R$ 2. 077 ,00" (negrito partido em pedacos)
    return re.sub(r"(R\$\s*[\d.]+)\s+,\s*(\d{2})\b", r"\1,\2", t)


def extrai(texto):
    t = limpa(texto)
    linhas = [l.strip() for l in t.splitlines() if l.strip()]
    norm = [sem_acentos(l).lower() for l in linhas]
    com = [i for i, l in enumerate(norm) if _A57.search(l)]
    if not com:
        return None
    # linha-titulo: a que cita o A57 com a capacidade; senao a 1a
    i = next((j for j in com if re.search(r"\b(?:128|256)\s?gb", norm[j])), com[0])
    if any(_ACESSORIO.search(norm[j]) for j in com):
        return None
    outros = set(re.findall(r"\b(?:a\d{2}|s2\d|redmi|poco|edge\s?\d+|razr|iphone|z\s?(?:fold|flip)\d?)\b", norm[i])) - {"a57"}
    if len(outros) >= 1:
        return None                           # comparativo, capa para varios modelos
    itens_lista = [l for l in norm if re.search(r"\|\s*por\s+r\$", l)]
    bloco = [norm[i]] if (len(itens_lista) > 2 and _VALOR.search(norm[i])) else norm   # "Baratos do dia": so a linha dele
    alvo = " ".join(norm[j] for j in com)
    caps = set(re.findall(r"\b(128|256)\s?gb", norm[i])) or set(re.findall(r"\b(128|256)\s?gb", " ".join(bloco)))
    cap = int(caps.pop()) if len(caps) == 1 else None
    combo = []
    for nome, r in _COMBO:
        if re.search(r, alvo) and not (nome in ("relogio", "fone", "Buds") and combo):
            combo.append(nome)
    pix = cartao = parcelas = None
    sem_juros = None
    cand = []
    for l in bloco:
        l_preco = l
        if _COMPARACAO.search(l):             # "so o relogio custa R$ 1.500", "ja esteve R$ 1.798" / titulo com comparacao
            continue
        m = _TOTAL_NX.search(l)
        if m and PISO <= _num(m.group(1)) <= TETO and int(m.group(2)) > 1:
            v, n = _num(m.group(1)), int(m.group(2))
            cartao, parcelas = v, n
            p = _PARC.search(l)
            if re.search(r"sem\s+juros|s/\s*juros", l) or (p and abs(int(p.group(1)) * _num(p.group(2)) - v) < 1):
                sem_juros = True
            l_preco = l[:m.start()] + l[m.end():]
            l_preco = _PARC.sub(" ", l_preco)
        else:
            p = _PARC.search(l)
            if p:
                n, v = int(p.group(1)), _num(p.group(2)) * int(p.group(1))
                if PISO <= v <= TETO and n > 1:
                    cartao, parcelas = round(v, 2), n
                    if re.search(r"sem\s+juros|s/\s*juros", l):
                        sem_juros = True
                l_preco = _PARC.sub(" ", l)
        for v in list(_VALOR.finditer(l_preco)) + list(_SEM_CIFRAO.finditer(l_preco)):
            x = _num(v.group(1))
            antes, depois = l_preco[:v.start()], l_preco[v.end():]
            if not PISO <= x <= TETO:
                continue
            if re.search(r"\bde\s*:?\s*$", antes) and not re.search(r"a\s+partir\s+de\s*$", antes):
                continue                      # "De: R$ 3.799,00"
            if re.match(r"\s*(?:off|de\s+desconto)", depois) or re.search(r"(?:cupom|desconto|acima|minimo|limite)\s*(?:de)?\s*:?\s*$", antes):
                continue
            if re.search(r"^\s*parcelado", depois) or re.search(r"parcelado\s*:?\s*$", antes):
                cartao = x
                continue
            cand.append((x, bool(re.search(r"\bpix\b|a\s+vista", l_preco))))
    no_pix = [x for x, p in cand if p]
    if no_pix:
        pix = min(no_pix)
    elif cand:
        pix = min(x for x, _ in cand)
    if pix is None and cartao is None:
        return None
    baixo = " ".join(norm)
    return {"titulo": linhas[i][:160], "capacidade": cap, "combo": combo, "pix": pix, "cartao": cartao, "parcelas": parcelas,
            "sem_juros": sem_juros, "pix_escrito": bool(no_pix),
            "cupom": cupom(linhas[i] if len(bloco) == 1 < len(norm) else texto), "condicao": [n for n, r in _CONDICAO if re.search(r, baixo)]}


def _versao(l):
    cap = re.search(r"\b(128|256)\s?gb", l)
    combo = next((n for n, r in _COMBO[:6] if re.search(r, l)), None)
    return (cap.group(1) if cap else None, combo)


def extrai_todas(texto):
    """Uma oferta por versao quando a postagem traz varias ("* Versao 128GB" / "* A57 + Watch9"), cada uma com o seu preco."""
    base = extrai(texto)
    if not base:
        return []
    linhas = [l.strip() for l in limpa(texto).splitlines() if l.strip()]
    norm = [sem_acentos(l).lower() for l in linhas]
    if len([l for l in norm if re.search(r"\|\s*por\s+r\$", l)]) > 2:
        return [base]
    tem_preco = lambda ls: any(_VALOR.search(x) or _SEM_CIFRAO.search(x) for x in ls if not _COMPARACAO.search(x))
    # cabecalho de versao: linha com capacidade ou acessorio, que nao e a comparacao nem a linha do cupom
    cab = [i for i, l in enumerate(norm) if any(_versao(l)) and not _COMPARACAO.search(l) and "cupom" not in l]
    blocos = [(c, (cab + [len(norm)])[n + 1]) for n, c in enumerate(cab)]
    blocos = [(a, b) for a, b in blocos if tem_preco(norm[a:b])]
    if len(blocos) < 2 or len({_versao(norm[a]) for a, _ in blocos}) < 2:
        return [base]
    out = []
    for a, b in blocos:
        cap, combo = _versao(norm[a])
        cab_txt = "Galaxy A57 " + (f"{cap}GB " if cap else (f"{base['capacidade']}GB " if base["capacidade"] else ""))
        cab_txt += " ".join([combo] if combo else ([] if len({_versao(norm[x])[1] for x, _ in blocos}) > 1 else base["combo"]))
        o = extrai(cab_txt + "\n" + _A57.sub("", "\n".join(linhas[a:b])))
        if o:
            out.append(dict(o, titulo=linhas[a][:160], cupom=o["cupom"] or base["cupom"], condicao=base["condicao"]))
    return out or [base]
