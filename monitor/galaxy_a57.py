"""Monitor do Samsung Galaxy A57 5G de 128 GB, novo (pedido de 30/12/2026).

Metas: até R$ 1.700 no Pix OU até R$ 1.900 no total parcelado sem juros. Qualquer cor. Os combos com relógio, pulseira ou
fone não têm meta de preço: são acompanhados à parte (se um deles couber na meta do celular, sai o 🎯 também).
Pelo Telegram vai só este produto:
- 🎯 na hora em que uma loja ou uma postagem de promoção bate a meta;
- 🟡 quando pode bater, mas falta confirmar algo (forma de pagamento, cupom, preço visto só no comparador), sem som;
- 📉 quando o menor preço do celular numa loja conhecida cai de novo (silencioso);
- 🎁 quando um combo fica mais barato que o menor preço visto nos últimos dias, em loja ou postagem (silencioso);
- o resumo do dia, às 9h de Brasília, e na primeira leitura.

Fontes de loja: Magazine Luiza (categoria "Galaxy A57": aparelho, loja oficial da marca e combos), vitrine oficial da
Samsung no Mercado Livre, KaBuM!, lojas VTEX pelo código de barras, loja da Samsung, AliExpress e Zoom (comparador, só
como apoio). Fontes de postagem: canais públicos do Telegram, Promobit, Canaltech Ofertas e Gatry.
A Amazon não é lida direto (o site recusa leitura automática): ela aparece pelas postagens e pelo Zoom.

Módulo à parte de propósito: o monitor antigo (monitor/run.py) continua desligado. O estado fica em
docs/data/galaxy_a57.json (só preços e o que já foi avisado).

Uso: python -m monitor.galaxy_a57 [--forcar | --so-resumo]
"""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Iterable, Optional
from urllib.parse import quote

import requests

from . import a57_posts, config, confianca, notificar
from .sources.magalu import _url_magalu, info_busca
from .sources.promobit import _HEADERS as H_PROMOBIT
from .sources.telegram_public import _mensagens, loja_no_texto
from .sources.vtex import _RE_NAO_E_CARTAO, _RE_PIX, _pix_nas_parcelas, _teasers
from .util import (HEADERS_HTML, HEADERS_JSON, agora, fmt_preco, get_html, get_json, http_get, iso_normaliza,
                   loja_canonica, next_data, parse_preco, sem_acentos)


def _env(nome: str, padrao: str) -> str:
    v = os.environ.get(nome, "").strip()
    return v or padrao


ALVO_PIX = float(_env("A57_ALVO_PIX", "1700"))
ALVO_PARCELADO = float(_env("A57_ALVO_PARCELADO", "1900"))
HORA_RESUMO = int(_env("A57_HORA_RESUMO", "9"))          # hora de Brasília; -1 desliga o resumo diário
POST_MAX_H = float(_env("A57_POST_MAX_H", "12"))         # postagem mais velha que isto não gera aviso
QUEDA_MINIMA = 0.02          # 📉 só quando o menor preço cai pelo menos isto desde o último aviso
SILENCIO_H = 12              # a mesma oferta não repete aviso enquanto continua aparecendo (e por tanto tempo depois)
FRACAO_SUSPEITA = 0.80       # vendedor desconhecido abaixo disto do menor preço confiável: aviso de cautela, sem 🎯
VALIDADE_H = 3               # leitura guardada de uma fonte que falhou ainda entra no resumo por este tempo
JANELA_COMBO_D = 7           # combo: compara com o menor preço visto nestes últimos dias
FRACAO_ERRO = 0.60           # combo postado abaixo disto do preço de loja, e na meta do celular: provável erro do canal
LIMITE_BRUTO = 12000         # tamanho da mensagem com os endereços dos links
PISO = 700.0                 # nenhum preço real do aparelho novo fica abaixo disto

ARQ_ESTADO = config.DIR_DADOS / "galaxy_a57.json"
ARQ_TEMP = config.RAIZ / "logs" / "a57_tmp.json"         # última leitura de cada fonte (não vai para o git)

EANS_128 = ("7892509149495", "7892509149198", "7892509149204", "7892509149211", "7892509149402", "7892509149419",
            "7892509149396", "7892509149389")
EANS_256 = frozenset(("7892509149181", "7892509149167", "7892509149174", "7892509149150", "7892509149341",
                      "7892509149365", "7892509149372", "7892509149358"))

# vendedores conhecidos do celular, além dos que já estão em listas_confianca.json. No Magalu vale o id (o nome de
# exibição é escolhido pelo vendedor); nas outras lojas, o nome.
CONFIAVEIS = {
    "Magazine Luiza": {"samsung", "lojaszema", "lojasmm"},
    "KaBuM!": {"zema oficial", "samsung"},
    "Webcontinental": {"lojas edmil", "edmil", "zema", "lojas zema", "lojas mm", "mm"},
    "Mercado Livre": {"loja oficial samsung"},
    "Samsung": {"samsung"},
    # "Webcontinental Marketplace" fica de fora: o nome esconde lojistas de terceiros
    "Casa&Video": {"casa&video"},
    "Angeloni": {"angeloni", "loja zema oficial"},
}

CANAIS = _env("A57_CANAIS", "xaviertechpromo,tecnoarthardware,cacadordesmartphones,hardmob_promo,LOOPechinchas,promotop,"
              "linguicapromocoes,IskandarSouza,achadosdotb,escolhasegura,tecnanofertas,peperaiohardware,vrlofertas,"
              "pelandobr,ofertasmundoconectado,cupons_desconto,nerdofertas,pechinchou,promobyteoficial,"
              "ctofertascelulares,ofertasadrenaline,urubupromo,promobugs1,ofertasdodia,cacadoresofertas,"
              "xaviertechpromogerais,cupomonline,promosnatela").split(",")


# ------------------------------------------------------------------------------------------------
# oferta e classificação do título
# ------------------------------------------------------------------------------------------------

@dataclass
class Item:
    fonte: str
    tipo: str                    # "loja" | "post" | "comparador"
    loja: str
    titulo: str
    url: str
    id: str
    pix: Optional[float] = None        # à vista (Pix, ou o preço único quando não há desconto no Pix)
    cartao: Optional[float] = None     # total no cartão
    parcelas: Optional[int] = None
    sem_juros: Optional[bool] = None   # None = não informado
    pix_escrito: bool = True           # False: a fonte não diz a forma de pagamento
    parcelado: bool = False            # a postagem diz que `cartao` é parcelado (mesmo sem o número de vezes)
    total_exato: bool = False          # `cartao` é n x parcela: o total de verdade, com ou sem juros
    vendedor: str = ""
    vendedor_id: str = ""
    combo: list = field(default_factory=list)      # ["Fit3"], ["Watch9"], ["Buds Core"]...
    valor_acessorio: Optional[float] = None        # preço do acessório vendido sozinho, no cartão (Magalu)
    cupom: str = ""
    desconto_cupom: Optional[tuple] = None         # ("absolute", 200.0) | ("percentage", 5.0): cupom na página
    publicado: str = ""
    capacidade_ok: bool = True                     # False: a postagem não diz se é 128 GB
    condicao: list = field(default_factory=list)   # "primeira compra", "cartao Mercado Pago"...
    link_loja: str = ""                            # postagem: link que leva à loja


_A57 = re.compile(r"(?<![a-z0-9])a ?57(?![0-9])|\ba576")
_USADO = re.compile(r"\b(?:usad[oa]|semi-?\s?nov[oa]|recondicionad[oa]|remanufaturad[oa]|vitrine|trocafy|trocafone|"
                    r"open ?box|caixa aberta|refurbished)\b")
_ACESSORIO = re.compile(r"\b(?:capas?|capinhas?|case|bumper|peliculas?|protetor|carregador|cabo|suporte|pulseiras?|placa|"
                        r"display|tampa|vidro|bateria|fonte|borrachinha|hidrogel|adesivo|lente|gaveta|slot|frontal|"
                        r"aro|chip)\b")
_COMPATIVEL = re.compile(r"\bcompativel|\b(?:para|p/)\s*(?:celular |smartphone )?(?:samsung )?(?:galaxy )?a ?57")
_COMBOS = (("Watch Ultra2", r"watch ?ultra ?2"), ("Watch Ultra", r"watch ?ultra"), ("Watch9", r"watch ?9"), ("Watch8", r"watch ?8"),
           ("Watch", r"smart ?watch|galaxy watch|\bwatch\b|\brelogio"), ("Fit3", r"\bfit ?3|smart ?band"),
           ("Buds3 FE", r"buds ?3 ?fe"), ("Buds Core", r"buds ?core"), ("Buds", r"\bbuds|\bfones?\b"))
RELOGIOS = {"Watch Ultra", "Watch Ultra2", "Watch9", "Watch8", "Watch", "relogio"}


def _na(s: object) -> str:
    return re.sub(r"\s+", " ", sem_acentos(str(s or "")).lower()).strip()


def classifica(titulo: str, referencia: str = "", caminho: str = "", itens: Iterable[str] = (),
               ean: str = "") -> tuple[str, list[str]]:
    """(classe, combo). classe: aparelho | combo | 256gb | acessorio | usado | sem_memoria | outro.

    No Magalu o combo vendido pela própria loja NÃO aparece no título ("Smartphone Samsung Galaxy A57 128GB Cinza"): o
    acessório está na referência, no endereço e em bundles, por isso eles entram aqui."""
    slug = re.sub(r"/p/.*$", "", caminho or "").replace("-", " ")
    base = _na(titulo)
    extra = _na(" ".join([referencia or "", slug, *itens]))
    tudo = f"{base} {extra}"
    m = _A57.search(base)
    if not m:
        return "outro", []
    if _USADO.search(tudo):
        return "usado", []
    if _ACESSORIO.search(base[:m.start()]) or _COMPATIVEL.search(base):
        return "acessorio", []
    ean = str(ean or "").strip()
    if ean in EANS_256 or re.search(r"\b(?:256|512) ?(?:gb)?\b", tudo):
        return "256gb", []
    if ean not in EANS_128 and not re.search(r"\b128 ?(?:gb)?\b", tudo):
        return "sem_memoria", []
    depois = base[m.end():] + " " + extra
    for nome, rx in _COMBOS:
        if re.search(rx, depois):
            return "combo", [nome]
    return "aparelho", []


def _preco(v: object) -> Optional[float]:
    p = parse_preco(v)
    return round(p, 2) if p and p >= PISO else None


# ------------------------------------------------------------------------------------------------
# fontes de loja
# ------------------------------------------------------------------------------------------------

MV = "https://www.magazinevoce.com.br"
URL_MAGALU = MV + "/magazinecanaltechbr/galaxy-a57/celulares-e-smartphones/s/te/ga57/?sortOrientation=asc&sortType=price"


def item_magalu(p: dict) -> Optional[Item]:
    bundles = [b for b in p.get("bundles") or [] if isinstance(b, dict)]
    classe, combo = classifica(p.get("title") or "", p.get("reference") or "", p.get("path") or "",
                               [b.get("title") or "" for b in bundles])
    if classe not in ("aparelho", "combo") or p.get("available") is False:
        return None
    pr, ins, sel = p.get("price") or {}, p.get("installment") or {}, p.get("seller") or {}
    cartao, pix = _preco(pr.get("fullPrice")), _preco(pr.get("bestPrice"))
    n = int(ins.get("quantity") or 0)
    juros = parse_preco(ins.get("interest"))
    acess = [b for b in bundles if not _A57.search(_na(b.get("title")))]
    valor = sum((parse_preco(b.get("price")) or 0) * int(b.get("quantity") or 1) for b in acess) or None
    cup, desc = "", None
    for t in sel.get("tags") or []:       # o melhor cupom da página, em reais
        v = parse_preco(t.get("discountValue"))
        if t.get("type") != "coupon" or not t.get("code") or not v:
            continue
        d = (str(t.get("discountType") or ""), float(v))
        if desc is None or _reais(d, cartao or 0) > _reais(desc, cartao or 0):
            cup, desc = t["code"], d
    titulo = p.get("title") or ""
    if combo and p.get("reference") and p["reference"] != "Samsung":
        titulo += " " + p["reference"]
    return Item("magalu", "loja", "Magazine Luiza", titulo, _url_magalu(p.get("path") or ""),
                str(p.get("variationId") or p.get("id") or p.get("path")), pix=pix or cartao, cartao=cartao,
                parcelas=n or None, sem_juros=None if not n else not juros, vendedor=sel.get("description") or "",
                vendedor_id=sel.get("id") or "", combo=combo, valor_acessorio=valor, cupom=cup, desconto_cupom=desc)


def _reais(desconto: Optional[tuple], preco: float) -> float:
    if not desconto:
        return 0.0
    tipo, v = desconto
    return v if tipo == "absolute" else preco * v / 100 if tipo == "percentage" else 0.0


def ler_magalu() -> list[Item]:
    prods = info_busca(get_html(URL_MAGALU))[0]
    if not prods:
        raise RuntimeError("página sem produtos")
    itens = [(p, item_magalu(p)) for p in prods]
    completados = 0
    for i, (p, it) in enumerate(itens):
        # a lista às vezes vem sem o Pix e sem o parcelamento: a página do produto tem os dois
        if it and not (p.get("price") or {}).get("bestPrice") and completados < 4:
            completados += 1
            time.sleep(1.5)
            try:
                nd = next_data(get_html(MV + p["path"])) or {}
                cheio = ((nd.get("props") or {}).get("pageProps") or {}).get("data", {}).get("product") or {}
                itens[i] = (p, item_magalu({**p, **{k: v for k, v in cheio.items() if v is not None}}))
            except (requests.RequestException, KeyError, ValueError) as e:
                print(f"[a57] magalu: página do produto não abriu ({type(e).__name__})")
    return [it for _, it in itens if it and it.pix]


URL_ML = "https://www.mercadolivre.com.br/loja/samsung/galaxy-a"
_DEC = json.JSONDecoder()


def cartoes_ml(pagina: str) -> list[dict]:
    """Cartões de produto do JSON embutido na vitrine (dentro de uma string: as aspas vêm escapadas)."""
    textos = [pagina]
    if '{\\"unique_id\\":' in pagina:
        textos.append(re.sub(r'\\(["\\/])', r"\1", pagina))
    out = []
    for t in textos:
        for m in re.finditer(r'\{"unique_id":', t):
            try:
                d, _ = _DEC.raw_decode(t, m.start())
            except ValueError:
                continue
            if isinstance(d, dict) and d.get("components") and d.get("metadata"):
                out.append(d)
    return out


def item_ml(card: dict) -> Optional[Item]:
    md = card["metadata"]
    c = {x.get("type"): x for x in card["components"] if isinstance(x, dict)}
    titulo = ((c.get("title") or {}).get("title") or {}).get("text") or ""
    classe, combo = classifica(titulo)
    if classe not in ("aparelho", "combo"):
        return None
    p = (c.get("price") or {}).get("price") or {}
    atual = _preco((p.get("current_price") or {}).get("value"))
    if not atual:
        return None
    no_pix = "pix" in _na(((p.get("discount_label") or {}).get("text") or "") + json.dumps(p, ensure_ascii=False))
    trilha = (md.get("tracks") or {}).get("price") or {}
    exato = _preco(trilha.get("price"))
    campanhas = {str(k.get("type")) for x in trilha.get("promotions") or [] if isinstance(x, dict)
                 for k in x.get("campaigns") or [] if isinstance(k, dict)}
    com_cupom = "SELLER_COUPON" in campanhas
    inst = p.get("installments") or {}
    val = {x.get("key"): parse_preco((x.get("price") or {}).get("value")) for x in inst.get("values") or []
           if isinstance(x, dict)}
    n = re.search(r"(\d{1,2})\s*x", inst.get("text") or "")
    sem_juros = bool(inst.get("no_interest"))
    total = val.get("price_total") or (atual if not no_pix else None)
    pix = exato if no_pix and exato and abs(exato - atual) < 1 else atual
    if "PIX" in campanhas and exato and exato < atual - 1:
        # cartão em destaque: o preço mostrado é o do cartão de crédito e o do Pix só vem nos metadados
        pix, no_pix, total = exato, True, val.get("price_total") or atual
    url = "https://" + str(md.get("url") or "www.mercadolivre.com.br/loja/samsung/galaxy-a").replace("\\u002F", "/")
    if md.get("id"):
        url += f"?pdp_filters=item_id%3A{md['id']}"
    return Item("mercadolivre", "loja", "Mercado Livre", titulo, url, str(md.get("id") or md.get("product_id") or titulo),
                pix=pix, cartao=round(total, 2) if total and sem_juros else None, parcelas=int(n.group(1)) if n else None,
                sem_juros=sem_juros, vendedor="Loja oficial Samsung", combo=combo,
                pix_escrito=no_pix or not com_cupom, condicao=["cupom no anuncio"] if com_cupom else [])


def ler_mercadolivre() -> list[Item]:
    r = http_get(URL_ML, headers=HEADERS_HTML)
    r.raise_for_status()
    r.encoding = "utf-8"
    if "account-verification" in r.url:
        raise RuntimeError("pediu verificação de conta")
    cartoes = cartoes_ml(r.text)
    if not cartoes:
        raise RuntimeError("vitrine sem produtos")
    por_id: dict[str, Item] = {}
    for d in cartoes:
        it = item_ml(d)
        if it and (it.id not in por_id or it.pix < por_id[it.id].pix):
            por_id[it.id] = it
    return list(por_id.values())


URL_KABUM = "https://www.kabum.com.br/busca/galaxy-a57"


def itens_kabum(pagina: str) -> list[Item]:
    dados = (((next_data(pagina) or {}).get("props") or {}).get("pageProps") or {}).get("data")
    if isinstance(dados, str):
        dados = json.loads(dados)
    lista = ((dados or {}).get("catalogServer") or {}).get("data")
    if not isinstance(lista, list):
        raise RuntimeError("página sem a lista de produtos")
    out = []
    for x in lista:
        classe, combo = classifica(x.get("name") or "")
        if classe not in ("aparelho", "combo") or not x.get("available") or (x.get("flags") or {}).get("isOpenbox"):
            continue
        cartao, pix = _preco(x.get("price")), _preco(x.get("priceWithDiscount"))
        of = x.get("offer") or {}
        if of and not of.get("isPrimeExclusive") and (of.get("startsAt") or 0) <= time.time() <= (of.get("endsAt") or 0):
            cartao, pix = _preco(of.get("price")) or cartao, _preco(of.get("priceWithDiscount")) or pix
        n = re.match(r"(\d+)x", str(x.get("maxInstallment") or ""))
        out.append(Item("kabum", "loja", "KaBuM!", x["name"], f"https://www.kabum.com.br/produto/{x['code']}",
                        str(x["code"]), pix=pix or cartao, cartao=cartao, parcelas=int(n.group(1)) if n else None,
                        sem_juros=True if n else None, vendedor=x.get("sellerName") or "KaBuM!", combo=combo))
    return [i for i in out if i.pix]


def ler_kabum() -> list[Item]:
    return itens_kabum(get_html(URL_KABUM))


# loja -> (endereço da API, endereço do site). A Casa&Video ficou de fora: recusa a leitura feita da nuvem (403) e o A57
# dela é o mesmo da Webcontinental, lida direto
LOJAS_VTEX = {
    "Americanas": ("https://www.americanas.com.br", "https://www.americanas.com.br"),
    "Mais Correios": ("https://www.maiscorreios.com.br", "https://www.maiscorreios.com.br"),
    "Fast Shop": (config.LOJAS_VTEX["Fast Shop"], "https://site.fastshop.com.br"),
    "Webcontinental": (config.LOJAS_VTEX["Webcontinental"], "https://www.webcontinental.com.br"),
    "Angeloni": ("https://www.angeloni.com.br/eletro", "https://eletro.angeloni.com.br"),
}


def itens_vtex(dados: list, loja: str, site: str, fonte: str) -> list[Item]:
    out = []
    for p in dados or []:
        for sku in p.get("items") or []:
            nome = p.get("productName") or ""
            classe, combo = classifica(nome, ean=sku.get("ean") or "")
            if classe not in ("aparelho", "combo"):
                continue
            for s in sku.get("sellers") or []:
                of = s.get("commertialOffer") or {}
                cartao = _preco(of.get("Price"))
                if not cartao or (of.get("AvailableQuantity") or 0) <= 0:
                    continue
                pix = _preco(_pix_nas_parcelas(of))
                for t in _teasers(of):
                    m = _RE_PIX.search(t)
                    if m:
                        pix = min(pix or cartao, round(cartao * (1 - int(m.group(1)) / 100), 2))
                        break
                n = max((i.get("NumberOfInstallments") or 0 for i in of.get("Installments") or []
                         if not (i.get("InterestRate") or 0)
                         and not _RE_NAO_E_CARTAO.search(sem_acentos(str(i.get("PaymentSystemName") or "")))), default=0)
                propria = str(s.get("sellerId") or "") == "1"
                out.append(Item(fonte, "loja", loja, nome, f"{site}/{p.get('linkText')}/p",
                                f"{sku.get('itemId')}|{s.get('sellerId')}", pix=min(pix or cartao, cartao), cartao=cartao,
                                parcelas=n or None, sem_juros=True if n > 1 else None,
                                vendedor=loja if propria else (s.get("sellerName") or "?"), combo=combo))
    return out


def ler_vtex(loja: str) -> list[Item]:
    api, site = LOJAS_VTEX[loja]
    q = "&".join(f"fq=alternateIds_Ean:{e}" for e in EANS_128)
    return itens_vtex(get_json(f"{api}/api/catalog_system/pub/products/search?{q}&_from=0&_to=49"), loja, site, "vtex")


def ler_vtex_combos(loja: str) -> list[Item]:
    """Os combos têm outro código de barras: só aparecem na busca por texto."""
    api, site = LOJAS_VTEX[loja]
    q = quote("kit galaxy a57 128gb")
    itens = itens_vtex(get_json(f"{api}/api/catalog_system/pub/products/search?ft={q}&_from=0&_to=49"), loja, site, "vtex")
    return [i for i in itens if i.combo]


URL_SAMSUNG = ("https://shop.samsung.com/br/api/io/_v/api/intelligent-search/product_search/"
               "?query=a57&count=50&page=1&locale=pt-BR&hideUnavailableItems=false")


def ler_samsung() -> list[Item]:
    itens = itens_vtex(get_json(URL_SAMSUNG).get("products") or [], "Samsung", "https://shop.samsung.com/br", "samsung")
    for i in itens:
        i.vendedor = "Samsung"
    return itens


URL_ALI = "https://pt.aliexpress.com/w/wholesale-samsung-galaxy-a57-128gb.html?minPrice=1200&maxPrice=4000"


def itens_aliexpress(pagina: str) -> list[Item]:
    i = pagina.find('"itemList":{"content":[')
    if i < 0:
        raise RuntimeError("página sem a lista de produtos")
    dados, _ = _DEC.raw_decode(pagina[i + len('"itemList":'):])
    out = []
    for x in dados.get("content") or []:
        titulo = (x.get("title") or {}).get("displayTitle") or ""
        sp = (x.get("prices") or {}).get("salePrice") or {}
        classe, combo = classifica(titulo)
        preco = _preco(sp.get("minPrice"))
        if classe not in ("aparelho", "combo") or sp.get("currencyCode") != "BRL" or not preco:
            continue
        pontos = x.get("sellingPoints") or []
        txt = re.sub(r"<[^>]+>", " ", " ".join(str(m.get("value")) for p in pontos for m in p.get("materials") or []
                                              if isinstance(m, dict)))
        n = re.search(r"(\d+)\s*x\s*R\$\s*[\d.,]+\s*sem\s+juros", txt, re.I)
        magalu = any("MAGALU" in str(p.get("source")) for p in pontos)
        out.append(Item("aliexpress", "loja", "AliExpress", titulo, f"https://pt.aliexpress.com/item/{x.get('productId')}.html",
                        str(x.get("productId")), pix=preco, cartao=preco if n else None,
                        parcelas=int(n.group(1)) if n else None, sem_juros=True if n else None,
                        vendedor="Magalu Store" if magalu else "", combo=combo))
    return out


def ler_aliexpress() -> list[Item]:
    # o cookie só escolhe o país e a moeda: sem ele, um computador fora do Brasil vê outro catálogo
    h = {**HEADERS_HTML, "Cookie": "aep_usuc_f=site=bra&c_tp=BRL&region=BR&b_locale=pt_BR"}
    r = requests.get(URL_ALI, headers=h, timeout=30)
    r.raise_for_status()
    r.encoding = "utf-8"
    return itens_aliexpress(r.text)


API_ZOOM = "https://api-v1.zoom.com.br"
ID_ZOOM = "13994393"
PAG_ZOOM = "https://www.zoom.com.br/celular/celular-samsung-a57-128gb-8-gb"
ZOOM_FORA = {"22906"}        # loja que aparece no comparador com o preço "de" no lugar do atual


def itens_zoom(produto: dict, busca: dict) -> list[Item]:
    out: dict[str, Item] = {}

    def junta(oid: object, nome: str, loja: str, lid: object, pix: object, par: dict, total: object,
              link: str = PAG_ZOOM) -> None:
        classe, combo = classifica(nome)
        p = _preco(pix)
        if classe not in ("aparelho", "combo") or str(lid) in ZOOM_FORA or not p or str(oid) in out:
            return
        n = int(par.get("amount_months") or 0)
        out[str(oid)] = Item("zoom", "comparador", loja_canonica(loja), nome, link, str(oid), pix=p,
                             cartao=_preco(total), parcelas=n or None, sem_juros=None, vendedor="", combo=combo,
                             pix_escrito=bool(n or _preco(total)))

    for o in produto.get("hits") or []:
        if o.get("condition") in (None, "NEW"):
            c = o.get("sales_condition") or {}
            s = o.get("seller") or {}
            junta(o.get("offer_id"), o.get("name") or "", s.get("name") or "?", s.get("id"), c.get("price"),
                  (c.get("installments") or [{}])[0], c.get("total_price"))
    for h in busca.get("hits") or []:
        if h.get("type") == "offer":
            i = h.get("installments") or {}
            junta(h.get("sourceId"), h.get("name") or "", h.get("merchantName") or "?", h.get("merchantId"), h.get("price"),
                  i, i.get("total_value"),
                  # a oferta que só vem da busca não aparece na página do produto: vale o endereço dela
                  "https://www.zoom.com.br" + h["url"] if str(h.get("url") or "").startswith("/") else PAG_ZOOM)
    return list(out.values())


def ler_zoom() -> list[Item]:
    h = {**HEADERS_JSON, "Origin": "https://www.zoom.com.br", "Referer": "https://www.zoom.com.br/"}
    r1 = requests.get(f"{API_ZOOM}/sale-condition/v1/product/{ID_ZOOM}", headers=h, timeout=30,
                      params={"order": "PRICE_ASC", "page": 1, "pageSize": 50})
    r1.raise_for_status()
    r2 = requests.post(f"{API_ZOOM}/search/items", headers=h, timeout=30, json={
        "pagination": {"hitsPerPage": 48, "page": 0}, "query": "samsung galaxy a57 128gb", "order": "default",
        "disableRefinementsStats": True, "enableCategorySuggestion": True, "refinements": []})
    r2.raise_for_status()
    return itens_zoom(r1.json(), r2.json())


# ------------------------------------------------------------------------------------------------
# fontes de postagem
# ------------------------------------------------------------------------------------------------

_NAO_E_LOJA = ("t.me/", "telegram.", "whatsapp.", "wa.me/", "instagram.", "youtube.", "youtu.be/", "tiktok.", "x.com/",
               "twitter.", "facebook.", "discord.", "linktr.ee")


def itens_do_texto(texto: str, fonte: str, post_id: str, url: str, publicado: str, links: Iterable[str] = (),
                   loja: str = "", cupom: str = "") -> list[Item]:
    links = [l for l in links if str(l).startswith("http") and not any(x in l.lower() for x in _NAO_E_LOJA)]
    if _USADO.search(_na(texto)):
        return []
    out = []
    meli = ["meli+"] if re.search(r"\bmeli ?(?:\+|mais\b)", _na(texto)) else []
    # "+ 757 moedas" é do preço; "Bot de Moedas Ali" é propaganda do canal
    com_moedas = any(re.search(r"\bmoedas\b", l) and not re.search(r"\b(?:bot|grupos?|canal|canais)\b", l)
                     for l in map(_na, texto.splitlines()))
    for n, o in enumerate(a57_posts.extrai_todas(texto)):
        if o["capacidade"] == 256 or not (o["pix"] or o["cartao"]):
            continue
        link = a57_posts.link_da_oferta(texto, links, o["pix"] or o["cartao"])
        lj = loja or _loja_do_post(texto, links, link)
        mais = meli + (["moedas"] if com_moedas and lj == "AliExpress" else [])
        out.append(Item(fonte, "post", lj, o["titulo"], url, post_id + (f"#{n}" if n else ""), pix=o["pix"],
                        cartao=o["cartao"], parcelas=o["parcelas"], sem_juros=o["sem_juros"],
                        pix_escrito=o["pix_escrito"], combo=list(o["combo"]), cupom=cupom or o["cupom"] or "",
                        publicado=publicado or "", capacidade_ok=o["capacidade"] == 128, condicao=list(o["condicao"]) + mais,
                        link_loja=link, parcelado=o["parcelado"], total_exato=o["total_exato"]))
    return out


def _loja_do_post(texto: str, links: list[str], link: str) -> str:
    """A loja da compra: a que a postagem anuncia ("Achado AliExpress", "oferta na Amazon"), a do link do produto ou a
    primeira citada no texto."""
    for m in re.finditer(r"^\W*achado\s+([\w .!&'-]{3,25})|\boferta\s+n[ao]\s+([\w .!&'-]{3,25})", texto, re.I | re.M):
        nome = loja_no_texto((m.group(1) or m.group(2)).strip(), [])
        if nome != "?":
            return loja_canonica(nome)
    if link and not re.search(r"^\s*📍", texto, re.M):
        nome = loja_no_texto("", [link])
        if nome != "?":
            return loja_canonica(nome)
    return loja_canonica(loja_no_texto(texto, links))


def _ler_canal(sessao: requests.Session, canal: str) -> list[Item]:
    r = sessao.get(f"https://t.me/s/{quote(canal)}?q=A57", headers=HEADERS_HTML, timeout=(5, 20))
    if r.status_code != 200 or "/s/" not in r.url:
        raise RuntimeError(f"HTTP {r.status_code}")
    out = []
    for m in _mensagens(r.text):
        if _idade_h(m["publicado"]) <= 48:
            out += itens_do_texto(m["texto"], "telegram", m["post"], f"https://t.me/{m['post']}", m["publicado"] or "",
                                  m["links"])
    time.sleep(0.7)
    return out


def ler_telegram() -> list[Item]:
    out: list[Item] = []
    falhas = []
    canais = [c.strip() for c in CANAIS if c.strip()]
    # uma sessão só: as conexões são reaproveitadas (abrir uma por canal deixava a leitura muito lenta)
    with requests.Session() as sessao, ThreadPoolExecutor(max_workers=3) as pool:
        tarefas = [(c, pool.submit(_ler_canal, sessao, c)) for c in canais]
        for canal, tarefa in tarefas:
            try:
                out += tarefa.result()
            except Exception as e:  # noqa: BLE001 - um canal com problema não derruba os outros
                falhas.append(f"{canal} ({type(e).__name__})")
    if falhas:
        print(f"[a57] telegram: {len(falhas)} de {len(canais)} canais sem resposta: {', '.join(falhas[:6])}")
    if len(falhas) > len(canais) / 2:
        raise RuntimeError(f"{len(falhas)} de {len(canais)} canais sem resposta")
    return out


def _de_site(fonte: str, pid: object, titulo: str, preco: object, loja: str, url: str, publicado: str, cupom: str = "",
             link: str = "", obs: str = "") -> list[Item]:
    """Postagem de site de promoção: o título e o preço vêm separados; a forma de pagamento só se o título disser."""
    p = _preco(preco)
    if not p:
        return []
    t = _na(titulo)
    escrita = "no Pix" if re.search(r"\bpix\b|a vista", t) else ""
    # o preço do site vale mais que um preço solto no título: fica só ele no texto lido pelo extrator
    limpo = re.sub(r"R\$\s*[\d.,]+", " ", titulo)
    itens = itens_do_texto(f"{limpo}\nR$ {p:.2f}".replace(".", ",") + f" {escrita}", fonte, str(pid), url, publicado,
                           [link] if link else [], loja=loja_canonica(loja), cupom=cupom)
    for i in itens:
        if re.search(r"\bparcelad[oa]\b|sem juros|\b\d{1,2} ?x\b", t) and not escrita:
            m = re.search(r"\b(\d{1,2}) ?x\b", t)
            i.pix, i.cartao, i.parcelas = None, p, int(m.group(1)) if m else None
            i.sem_juros = True if "sem juros" in t else None
            i.parcelado, i.total_exato = True, False
        if obs and not i.cupom:
            i.cupom = a57_posts.cupom(obs) or ""
    return itens


def ler_promobit() -> list[Item]:
    out: dict[str, Item] = {}
    for q in ("galaxy a57", "samsung a57 128gb"):
        d = get_json(f"https://api.promobit.com.br/search?q={quote(q)}", headers=H_PROMOBIT)
        for x in d.get("active_offers") or []:
            for i in _de_site("promobit", x.get("offer_id"), x.get("offer_title") or "", x.get("offer_price"),
                              x.get("store_name") or "?", f"https://www.promobit.com.br/oferta/{x.get('offer_slug')}/",
                              iso_normaliza(x.get("offer_published")) or "", x.get("offer_coupon") or ""):
                out.setdefault(i.id, i)
    return list(out.values())


URL_CT = "https://ofertas.canaltech.com.br/produto/samsung/celulares-e-smartphones/samsung-galaxy-a57-128-gb-5g/"


def itens_canaltech(pagina: str) -> list[Item]:
    partes = re.findall(r'self\.__next_f\.push\(\[1,"(.*?)"\]\)', pagina, re.S)
    if not partes:
        raise RuntimeError("página sem os dados")
    f = "".join(json.loads('"' + p + '"') for p in partes)
    out: dict[str, Item] = {}
    for m in re.finditer(r'\{"id":\d+,"titulo":', f):
        try:
            x = _DEC.raw_decode(f, m.start())[0]
            d, mes, a = x["data"][:10].split("/")
            quando = f"{a}-{mes}-{d}T{x['data'][11:]}-03:00"
        except (ValueError, KeyError, TypeError):
            continue
        if x.get("status") != 1:
            continue
        for i in _de_site("canaltech", x["id"], x["titulo"], (x.get("preco") or {}).get("valor"),
                          (x.get("loja") or {}).get("nome") or "?", x.get("url") or URL_CT, quando):
            if (x.get("flags") or 0) & 512 and not i.cupom:
                i.condicao.append("cupom na página da postagem")
            out.setdefault(i.id, i)
    return list(out.values())


def ler_canaltech() -> list[Item]:
    return itens_canaltech(get_html(URL_CT))


def ler_gatry() -> list[Item]:
    out = []
    for p in get_json("https://gatry.com/v1/promotions?q=galaxy%20a57&limit=30").get("promotions") or []:
        if p.get("status") == "active":
            out += _de_site("gatry", p.get("id"), p.get("title") or "", (p.get("price_cents") or 0) / 100,
                            p.get("store_name") or "?", f"https://gatry.com/promocoes/{p.get('id')}/{p.get('slug')}",
                            iso_normaliza(p.get("created_at")) or "", p.get("code") or "", p.get("url") or "",
                            p.get("last_comment_body") or "")
    return out


# nome -> (função, intervalo mínimo entre leituras em minutos)
FONTES: dict[str, tuple[Callable[[], list[Item]], int]] = {
    "Magazine Luiza": (ler_magalu, 0),
    "Mercado Livre": (ler_mercadolivre, 8),
    "KaBuM!": (ler_kabum, 12),
    **{l: ((lambda l=l: ler_vtex(l)), 14) for l in LOJAS_VTEX},
    "Americanas (combos)": (lambda: ler_vtex_combos("Americanas"), 14),    # única com combos cadastrados (30/12/2026)
    "Samsung": (ler_samsung, 55),
    "AliExpress": (ler_aliexpress, 28),
    "Zoom": (ler_zoom, 28),
    "canais do Telegram": (ler_telegram, 0),
    "Promobit": (ler_promobit, 8),
    "Canaltech Ofertas": (ler_canaltech, 8),
    "Gatry": (ler_gatry, 28),
}


# ------------------------------------------------------------------------------------------------
# regras: meta, confiança e repetição
# ------------------------------------------------------------------------------------------------

def _dt(iso: str) -> Optional[datetime]:
    try:
        d = datetime.fromisoformat(iso)
    except (TypeError, ValueError):
        return None
    return d if d.tzinfo else d.replace(tzinfo=agora().tzinfo)


def _idade_h(iso: Optional[str]) -> float:
    d = _dt(iso or "")
    return (agora() - d).total_seconds() / 3600 if d else 9e9


def confiavel(i: Item) -> bool:
    """Vendedor conhecido (lista do repositório ou a do celular). Só para oferta lida na própria loja."""
    if i.tipo != "loja":
        return False
    if i.vendedor_id:
        chave = i.vendedor_id.lower()
    else:
        chave = _na(i.vendedor)
    if chave in CONFIAVEIS.get(i.loja, ()):
        return True
    if i.vendedor and _na(i.vendedor) == _na(i.loja) and not i.vendedor_id:
        return True
    return confianca.classifica_por_lista(_oferta(i))[0] == confianca.CONFIAVEL


def reprovado(i: Item) -> bool:
    return i.tipo == "loja" and confianca.classifica_por_lista(_oferta(i))[0] == confianca.REPROVADO


def _oferta(i: Item) -> dict:
    return {"loja": i.loja, "vendedor": i.vendedor, "id": i.id, "url": i.url, "titulo": i.titulo,
            "extra": {"vendedor_id": i.vendedor_id} if i.vendedor_id else {}}


def metas(i: Item) -> list[str]:
    """As metas batidas COM CERTEZA pelo que a fonte informa: "pix" e/ou "parcelado"."""
    out = []
    if i.pix and i.pix <= ALVO_PIX:
        out.append("pix")
    if i.cartao and i.cartao <= ALVO_PARCELADO and i.sem_juros is not False and (
            (i.parcelas or 0) > 1 or (i.tipo == "post" and i.parcelado)):
        out.append("parcelado")
    return out


def duvidas(i: Item) -> list[str]:
    """O que falta confirmar para dizer que a meta foi batida (vazio = nada)."""
    out = []
    if i.tipo == "comparador":
        out.append("preço visto só no comparador Zoom, confira na loja")
    if not i.capacidade_ok:
        out.append("a postagem não diz se é a versão de 128 GB")
    for c in i.condicao:
        if c in ("primeira compra", "conta nova"):
            out.append("vale só para conta nova ou primeira compra")
        elif c == "cartao Mercado Pago":
            out.append("pode exigir o cartão Mercado Pago")
        elif c == "plano de troca":
            out.append("pode exigir entregar um aparelho usado na troca")
        elif c == "moedas":
            out.append("o preço usa moedas do aplicativo do AliExpress")
        elif c == "meli+":
            out.append("o cupom pode exigir a assinatura Meli+")
    # total de n x parcela já é o que se paga; e um total parcelado que cabe na meta do Pix está na meta de todo jeito
    if metas(i) == ["parcelado"] and i.sem_juros is None and not i.total_exato and i.cartao > ALVO_PIX:
        out.append("não informa se o parcelado é sem juros")
    return out


def quase(i: Item) -> str:
    """Motivo pelo qual a oferta PODE bater a meta sem que a fonte confirme ("" = não pode)."""
    if metas(i):
        return ""
    if i.tipo == "post" and i.pix and not i.pix_escrito and not i.cartao and i.pix <= ALVO_PARCELADO:
        return "a postagem não diz se esse preço vale parcelado; se valer, está na meta"
    if i.tipo == "comparador" and i.pix and not i.pix_escrito and i.pix <= ALVO_PARCELADO:
        return "o comparador não diz se esse preço vale parcelado; se valer, está na meta"
    if i.desconto_cupom and i.cupom:
        pix, cartao = (v or 9e9 for v in _finais(i))
        if pix <= ALVO_PIX or (cartao <= ALVO_PARCELADO and i.sem_juros is not False):
            return (f"com o cupom {i.cupom} da página ficaria perto de {fmt_preco(pix)} no Pix ou {fmt_preco(cartao)} no "
                    "cartão, se ele valer para este anúncio")
    return ""


def nivel(i: Item, referencia: Optional[float]) -> str:
    """"certa" (🎯), "possivel" (🟡), "suspeita" (⚠️) ou "" (fora da meta)."""
    if reprovado(i):
        return ""
    bate = metas(i)
    if not bate and not quase(i):
        return ""
    menor = min(v for v in (i.pix, i.cartao) if v)
    if i.tipo == "loja" and not confiavel(i) and referencia and menor < referencia * FRACAO_SUSPEITA:
        return "suspeita"
    if i.tipo == "loja" and not confiavel(i) and not referencia:
        return "possivel"             # sem nenhuma loja conhecida para comparar, não dá para dizer que é certa
    return "certa" if bate and not duvidas(i) else "possivel"


def _finais(i: Item) -> tuple[Optional[float], Optional[float]]:
    """(Pix, cartão) já com o cupom que a própria página da loja mostra."""
    return tuple(round(v - _reais(i.desconto_cupom, v), 2) if v else None for v in (i.pix, i.cartao))


def _grupo(i: Item) -> str:
    if not i.combo:
        return "aparelho"
    return "relogio" if set(i.combo) & RELOGIOS else "fone"


GENERICOS = {"Watch", "Buds"}       # a fonte não diz o modelo do acessório
_IGUAIS = {"relogio": "Watch", "fone": "Buds", "Watch Ultra2": "Watch Ultra"}


def _acessorios(combo: Iterable[str]) -> list[str]:
    """Os nomes dos acessórios num padrão só (postagens e lojas escrevem de jeitos diferentes)."""
    return sorted({_IGUAIS.get(c, c) for c in combo})


def _mesmo_combo(a: dict, i: Item, preco_igual: bool) -> bool:
    antes, agora_ = set(_acessorios(a.get("combo") or [])), set(_acessorios(i.combo))
    if antes == agora_:
        return True
    if not agora_:           # há canal que posta o combo sem citar o acessório: com o mesmo preço, é a mesma promoção
        return preco_igual
    if a.get("grupo") == _grupo(i) and (antes <= GENERICOS or agora_ <= GENERICOS):
        return preco_igual   # "relógio" num canal e "Watch9" no outro
    return False             # acessório novo: o combo interessa mais que o aviso que já saiu


def mesma_oferta(a: dict, i: Item) -> bool:
    """O aviso `a` já cobriu esta oferta? Só se for a mesma promoção: mesma loja, mesmo combo, preço não menor (1%) e,
    nas postagens, o mesmo cupom ou publicação até SILENCIO_H horas depois do aviso."""
    tipo = a.get("tipo") or "post"
    if tipo == "comparador" and i.tipo != "comparador":
        return False         # preço não confirmado não cala a loja nem a postagem
    antes, novos = a.get("final") or [a.get("pix"), a.get("cartao")], _finais(i)
    comuns = [(x, y) for x, y in zip(antes, novos) if x and y]
    igual = any(abs(x - y) <= 2 for x, y in comuns)
    if comuns:
        nao_menor = all(y >= x * 0.99 for x, y in comuns)
    else:                    # um só com o Pix e o outro só com o parcelado
        nao_menor = min(v for v in novos if v) >= min(v for v in antes if v) * 0.99
    horas = _idade_h(a.get("quando")) - (_idade_h(i.publicado) if i.tipo == "post" else 0)     # do aviso até a oferta
    if "?" in (a.get("loja"), i.loja):
        # loja não identificada: só a mesma promoção repetida em outro canal (mesmo preço, no mesmo período)
        return i.tipo == "post" and igual and horas <= SILENCIO_H and _mesmo_combo(a, i, igual)
    if a.get("loja") != i.loja:
        return False
    if not nao_menor or not _mesmo_combo(a, i, igual):
        return False
    if i.tipo == "loja" and tipo == "post":
        # a oferta lida na loja é confirmada: a postagem só a cala se for o mesmo preço e o aviso for recente
        return igual and horas <= SILENCIO_H
    if tipo == "loja" and not a.get("conf", True) and (i.tipo == "post" or confiavel(i)):
        return i.tipo == "post" and igual       # o aviso era de um vendedor desconhecido
    if i.tipo == "post" and tipo == "post":
        return horas <= SILENCIO_H or bool(i.cupom and i.cupom == a.get("cupom"))
    return True


def _ja_avisado(estado: dict, i: Item, niv: str) -> bool:
    peso = {"suspeita": 0, "possivel": 1, "certa": 2}
    for a in estado.get("avisos") or []:
        if peso.get(a.get("nivel"), 0) < peso[niv] or not mesma_oferta(a, i):
            continue
        mesmo_tipo = (a.get("tipo") or "post") == i.tipo
        # postagem do mesmo período do aviso fica coberta para sempre; o resto, enquanto continuar aparecendo
        if not (mesmo_tipo and i.tipo == "post") and _idade_h(a.get("visto")) > SILENCIO_H:
            continue
        if i.tipo == "post" and mesmo_tipo and _idade_h(a.get("quando")) - _idade_h(i.publicado) > SILENCIO_H \
                and _idade_h(a.get("visto")) - _idade_h(i.publicado) > SILENCIO_H:
            continue         # o mesmo cupom voltou depois de mais de 12 h sem aparecer
        # continua no ar: renova o silêncio (de 2 em 2 horas, para o arquivo não mudar a cada leitura)
        if mesmo_tipo and _idade_h(a.get("visto")) >= 2 and (i.tipo != "post" or _idade_h(i.publicado) < _idade_h(a["visto"])):
            a["visto"] = agora().isoformat(timespec="minutes") if i.tipo != "post" else i.publicado
        return True
    return False


# ------------------------------------------------------------------------------------------------
# mensagens
# ------------------------------------------------------------------------------------------------

def _e(s: object) -> str:
    return html.escape(str(s or ""), quote=True)


def _link(url: str, rotulo: str) -> str:
    return f'<a href="{_e(url)}">{_e(rotulo)}</a>' if str(url).startswith("http") else _e(rotulo)


def _nome_combo(i: Item) -> str:
    nomes = {"relogio": "relógio", "fone": "fone", "Watch": "relógio Galaxy Watch", "Buds": "fone Galaxy Buds",
             "Fit3": "pulseira Galaxy Fit3"}
    nome = " + ".join(nomes.get(c, f"Galaxy {c}") for c in i.combo)
    mm = re.search(r"\b(4\d) ?mm\b", _na(i.titulo)) if set(i.combo) & RELOGIOS else None
    return nome + (f" {mm.group(1)} mm" if mm else "")


def _precos(i: Item) -> str:
    out = []
    juros = " sem juros" if i.sem_juros else " (confira os juros)" if i.sem_juros is None else " com juros"
    if i.pix and i.pix == i.cartao and (i.parcelas or 0) > 1 and not i.pix_escrito and "cupom no anuncio" not in i.condicao:
        return f"<b>{fmt_preco(i.cartao)}</b> em até {i.parcelas}x{juros}"
    if i.pix:
        out.append(f"<b>{fmt_preco(i.pix)}</b>" + (" no Pix" if i.pix_escrito and i.pix != i.cartao else " à vista"
                                                 if i.pix_escrito else " com cupom" if "cupom no anuncio" in i.condicao else ""))
    if i.cartao and (i.parcelas or 0) > 1:
        out.append(f"<b>{fmt_preco(i.cartao)}</b> em {i.parcelas}x{juros}")
    elif i.cartao and i.parcelado:
        out.append(f"<b>{fmt_preco(i.cartao)}</b> parcelado{juros}")
    elif i.cartao and i.cartao != i.pix:
        out.append(f"{fmt_preco(i.cartao)} no cartão")
    return " · ".join(out)


def _vendido_por(i: Item) -> str:
    if i.tipo != "loja" or not i.vendedor or _na(i.vendedor) in (_na(i.loja), "magalu"):
        return ""
    if i.vendedor == "Loja oficial Samsung" or i.vendedor_id == "samsung":
        return "loja oficial Samsung"
    return i.vendedor.title() if i.vendedor.isupper() else i.vendedor


def _quando(iso: str) -> str:
    d = _dt(iso)
    if not d:
        return ""
    d = d.astimezone(agora().tzinfo)
    return f"{d:%H:%M}" if d.date() == agora().date() else f"{d:%d/%m %H:%M}"


def _origem(i: Item) -> str:
    return "@" + i.id.split("/")[0] if i.fonte == "telegram" else {"promobit": "Promobit", "canaltech": "Canaltech Ofertas",
                                                                 "gatry": "Gatry"}.get(i.fonte, i.fonte)


def _como_chegar_no_preco(i: Item) -> list[str]:
    """Cupom e outras condições do preço anunciado."""
    L = []
    if i.cupom:
        L.append(f"🎟 Cupom: <code>{_e(i.cupom)}</code>")
    elif "cupom na página da postagem" in i.condicao:
        L.append("🎟 Precisa de cupom: o código está na postagem")
    elif "cupom na pagina" in i.condicao:
        L.append("🎟 Precisa resgatar ou aplicar um cupom na página antes de comprar")
    if "cupom no anuncio" in i.condicao:
        L.append("🎟 Precisa ativar o cupom na página do anúncio")
    if "cupom pelo WhatsApp" in i.condicao:
        L.append("💬 O cupom é pedido pelo WhatsApp do Magalu: veja como na postagem")
    if "so no app" in i.condicao:
        L.append("📲 Esse preço vale só no aplicativo da loja")
    return L


def mensagem_alerta(i: Item, niv: str) -> str:
    combo = f" + {_nome_combo(i)}" if i.combo else ""
    if niv == "certa":
        qual = " e ".join({"pix": "Pix", "parcelado": "parcelado"}[m] for m in metas(i))
        cab = f"🎯 <b>Galaxy A57 128GB{_e(combo)}: bateu a meta ({qual})</b>"
    elif niv == "suspeita":
        cab = f"⚠️ <b>Galaxy A57 128GB{_e(combo)}: preço baixo demais, desconfie</b>"
    else:
        cab = f"🟡 <b>Galaxy A57 128GB{_e(combo)}: pode bater a meta, confira</b>"
    L = [cab, _precos(i)]
    por = _vendido_por(i)
    L.append(f"🏬 {_e(i.loja if i.loja != '?' else 'loja não identificada')}" + (f", vendido por {_e(por)}" if por else ""))
    L += _como_chegar_no_preco(i)
    if i.combo and niv != "suspeita":
        L.append(f"🎁 Já vem com {_e(_nome_combo(i))}")
    notas = duvidas(i) + ([quase(i)] if quase(i) else [])
    if niv == "suspeita":
        notas.insert(0, "vendedor desconhecido e preço muito abaixo das lojas conhecidas: pode ser golpe, eu não compraria "
                        "sem conferir as avaliações")
    elif i.tipo == "loja" and not confiavel(i):
        notas.append("vendedor fora da minha lista de conhecidos: olhe as avaliações antes de comprar")
    elif i.tipo == "post":
        notas.append("confira na loja o preço final e quem vende")
    for n in notas:
        L.append(f"🔎 {_e(n[0].upper() + n[1:])}.")
    if i.tipo == "post":
        L.append(f"📣 {_e(_origem(i))}, {_quando(i.publicado)}")
        L.append(" · ".join(([_link(i.link_loja, "🛒 abrir na loja")] if i.link_loja else []) +
                            [_link(i.url, "ver a postagem")]))
    else:
        L.append(_link(i.url, "🛒 abrir na loja" if i.tipo == "loja" else "🔗 abrir a oferta pelo Zoom" if "/lead?" in i.url
                       else "🔗 ver no comparador"))
    return "\n".join(L)


def _linha(n: int, i: Item) -> str:
    por = _vendido_por(i)
    marca = "" if confiavel(i) else " 🔎"
    return (f"{n}. {_precos(i)}\n    {_link(i.url, i.loja)}" + (f" ({_e(por)})" if por else "") + marca)


def _melhores(itens: list[Item], chave: Callable[[Item], float], por: Callable[[Item], object], n: int) -> list[Item]:
    vistos: dict[object, Item] = {}
    for i in sorted(itens, key=chave):
        vistos.setdefault(por(i), i)
    return list(vistos.values())[:n]


def parcelado_ok(i: Item) -> bool:
    return bool(i.cartao and (i.parcelas or 0) > 1 and i.sem_juros)


def mensagem_resumo(itens: list[Item], estado: dict, falhas: list[str], antigas: bool = False) -> str:
    """`antigas`: os preços de loja são da última leitura conhecida (nenhuma loja respondeu agora)."""
    lojas = [i for i in itens if i.tipo == "loja" and i.pix and not reprovado(i)]
    ref = _referencia(lojas, estado)
    # vendedor desconhecido com preço muito baixo não vira "melhor preço"
    lojas = [i for i in lojas if confiavel(i) or not ref or i.pix >= ref * FRACAO_SUSPEITA]
    so_cel = [i for i in lojas if not i.combo]
    L = [f"📱 <b>Galaxy A57 128GB: resumo de {agora():%d/%m, %H:%M}</b>",
         f"🎯 Meta: até {_curto(ALVO_PIX)} no Pix ou até {_curto(ALVO_PARCELADO)} parcelado sem juros", ""]
    posts = [i for i in itens if i.tipo == "post" and _idade_h(i.publicado) <= 24]
    post_na_meta = [i for i in posts if nivel(i, ref) == "certa"]
    if antigas:
        L.append("⚠️ Nenhuma loja respondeu agora: os preços abaixo são da última leitura.")
    if any(nivel(i, ref) == "certa" for i in lojas):
        L.append("✅ <b>Tem loja na meta agora</b> (veja abaixo)")
    elif post_na_meta:
        L.append("✅ <b>Teve promoção na meta nas últimas 24 h</b> (veja em 📣, pode já ter acabado)")
    if lojas and not any(metas(i) for i in lojas):
        base = so_cel or lojas               # a meta é do celular: o combo não entra na conta do que falta
        p = min(base, key=lambda i: i.pix)
        parc = min((i for i in base if parcelado_ok(i)), key=lambda i: i.cartao, default=None)
        falta = f"{'Nas lojas ainda' if post_na_meta else 'Ainda'} não bateu: faltam {_curto(p.pix - ALVO_PIX)} no Pix"
        if parc:
            falta += f" ou {_curto(parc.cartao - ALVO_PARCELADO)} no parcelado"
        L.append(falta + ".")
    L.append("")
    if so_cel:
        L.append("💰 <b>Só o celular, mais barato por loja</b>")
        L += [_linha(n, i) for n, i in enumerate(_melhores(so_cel, lambda i: i.pix, lambda i: i.loja, 6), 1)]
        parc = min((i for i in so_cel if parcelado_ok(i)), key=lambda i: i.cartao, default=None)
        if parc:
            L.append(f"💳 Melhor parcelado: <b>{fmt_preco(parc.cartao)}</b> em {parc.parcelas}x, {_link(parc.url, parc.loja)}")
        L.append("")
    for titulo, grupo in (("🎧 <b>Com fone ou pulseira</b>", "fone"), ("⌚ <b>Com relógio</b>", "relogio")):
        g = [i for i in lojas if _grupo(i) == grupo]
        if not g:
            continue
        L.append(titulo)
        for n, i in enumerate(_melhores(g, lambda i: i.pix, lambda i: tuple(_acessorios(i.combo)), 4), 1):
            L.append(f"{n}. + {_e(_nome_combo(i))}: {_precos(i)}\n    {_link(i.url, i.loja)}" +
                     (f" ({_e(_vendido_por(i))})" if _vendido_por(i) else ""))
            if i.valor_acessorio and i.cartao and i.cartao > i.valor_acessorio:
                L.append(f"    descontando o acessório ({_curto(i.valor_acessorio)} sozinho), o celular sai por "
                         f"{_curto(i.cartao - i.valor_acessorio)} no cartão")
        L.append("")
    # primeiro as que estão na meta, para não caírem fora do limite
    posts = _melhores(posts, lambda i: (nivel(i, ref) != "certa", i.pix or i.cartao),
                      lambda i: (i.loja, tuple(_acessorios(i.combo)), round((i.pix or i.cartao) / 10)), 99)
    kits = [i for i in posts if i.combo]     # primeiro o mais barato de cada acessório; o resto só completa as vagas
    cada = _melhores(kits, lambda i: 0, _chave_combo, 99)
    kits = sorted((cada + [i for i in kits if i not in cada])[:max(4, len(cada))], key=kits.index)
    for titulo, lista in (("📣 <b>Promoções do celular postadas nas últimas 24 h</b>", [i for i in posts if not i.combo][:4]),
                          ("📣 <b>Combos postados nas últimas 24 h</b>", kits)):
        if lista:
            L.append(titulo)
        for i in lista:
            L.append(f"• {_precos(i)}{_e(' + ' + _nome_combo(i)) if i.combo else ''}, "
                     f"{_e(i.loja if i.loja != '?' else 'loja não identificada')}"
                     + (f", cupom <code>{_e(i.cupom)}</code>" if i.cupom else "")
                     + f" ({_link(i.url, _origem(i))}, {_quando(i.publicado)})")
        if lista:
            L.append("")
    zoom = [i for i in itens if i.tipo == "comparador" and not i.combo and so_cel and i.pix < min(x.pix for x in so_cel)]
    for i in _melhores(zoom, lambda i: i.pix, lambda i: i.loja, 1):
        L.append(f"👀 O comparador Zoom mostra {fmt_preco(i.pix)} na {_e(i.loja)}, não confirmado ({_link(i.url, 'ver')})")
    m = (estado.get("minimo") or {}).get("aparelho")
    if m:
        L.append(f"📉 Menor preço de loja desde {_e(estado.get('inicio', '30/12'))}: {fmt_preco(m['pix'])} "
                 f"({_e(m['loja'])}, {_e(m['quando'])})")
    if falhas:
        L.append(f"⏳ Sem resposta agora: {_e(', '.join(falhas))}")
    if any(not confiavel(i) for i in _melhores(so_cel, lambda i: i.pix, lambda i: i.loja, 6)):
        L.append("🔎 = vendedor fora da minha lista de conhecidos")
    L.append("Aviso na hora se bater a meta ou se um combo ficar mais barato (os combos não têm meta).")
    return _corta(L)


def _curto(v: float) -> str:
    return fmt_preco(v)[:-3] if abs(v - round(v)) < 0.005 else fmt_preco(v)


def visivel(texto: str) -> int:
    """Tamanho que o Telegram conta: o texto sem as marcações (os endereços dos links não contam)."""
    return len(html.unescape(re.sub(r"<[^>]+>", "", texto)))


def _corta(linhas: list[str], limite: int = 3900) -> str:
    """Tira linhas inteiras até caber (nunca corta no meio de uma marcação)."""
    linhas = list(linhas)
    while (visivel("\n".join(linhas)) > limite or len("\n".join(linhas)) > LIMITE_BRUTO) and len(linhas) > 6:
        linhas.pop(-4)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(linhas)).strip()


# ------------------------------------------------------------------------------------------------
# rodada
# ------------------------------------------------------------------------------------------------

def _ler(arq: Path) -> dict:
    try:
        d = json.loads(arq.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _ler_estado() -> dict:
    """O estado publicado. Arquivo quebrado (marcas de conflito do git) volta ao último commit em vez de virar vazio:
    sem o estado, todos os avisos e o resumo sairiam de novo."""
    d = _ler(ARQ_ESTADO)
    if d or not ARQ_ESTADO.exists():
        return d
    print("[a57] estado ilegível; recuperando o do último commit")
    try:
        r = subprocess.run(["git", "show", "HEAD:./" + ARQ_ESTADO.name], cwd=ARQ_ESTADO.parent, capture_output=True, timeout=30)
        d = json.loads(r.stdout.decode("utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError, subprocess.SubprocessError):
        return {}


def _gravar(arq: Path, dados: dict) -> None:
    arq.parent.mkdir(parents=True, exist_ok=True)
    novo = json.dumps(dados, ensure_ascii=False, indent=1, sort_keys=True) + "\n"
    if not arq.exists() or arq.read_text(encoding="utf-8") != novo:
        arq.write_text(novo, encoding="utf-8")


def coletar(tmp: dict) -> tuple[list[Item], set[str], list[str]]:
    """(itens válidos de todas as fontes, nomes das fontes lidas agora, fontes sem resposta)."""
    guardado = tmp.setdefault("fontes", {})
    todos: list[Item] = []
    lidas: set[str] = set()
    falhas: list[str] = []
    for nome, (func, minutos) in FONTES.items():
        g = guardado.setdefault(nome, {})
        if minutos and not g.get("erro") and _idade_h(g.get("quando")) * 60 < minutos:
            todos += [Item(**x) for x in g.get("itens") or []]
            continue
        t0 = time.time()
        try:
            itens = func()
            g.update(quando=agora().isoformat(timespec="seconds"), itens=[asdict(i) for i in itens], erro="")
            lidas.add(nome)
            todos += itens
            melhor = min((i.pix or i.cartao for i in itens), default=None)
            print(f"[a57] {nome}: {len(itens)} ofertas, menor {fmt_preco(melhor)} ({time.time() - t0:.0f}s)")
        except Exception as e:  # noqa: BLE001 - uma fonte com problema não derruba as outras
            g["erro"] = f"{type(e).__name__}: {e}"[:200]
            falhas.append(nome)
            print(f"[a57] {nome}: SEM RESPOSTA ({g['erro']})")
            if _idade_h(g.get("quando")) <= VALIDADE_H:
                todos += [Item(**x) for x in g.get("itens") or []]
    return todos, lidas, falhas


def referencia(itens: list[Item]) -> Optional[float]:
    """Menor preço à vista do celular sozinho entre os vendedores conhecidos."""
    return min((i.pix for i in itens if i.pix and not i.combo and confiavel(i)), default=None)


def _referencia(itens: list[Item], estado: dict) -> Optional[float]:
    """A menor entre a referência de agora e a guardada nas últimas 48 h (uma loja que falha não muda a régua)."""
    g = estado.get("referencia") or {}
    guardada = g.get("pix") if _idade_h(g.get("quando")) <= 48 else None
    return min((v for v in (referencia(itens), guardada) if v), default=None)


def guardar_referencia(itens: list[Item], estado: dict) -> None:
    atual, g = referencia(itens), estado.get("referencia") or {}
    h = _idade_h(g.get("quando"))
    # regrava quando baixa, quando vence ou, se continua igual, de 12 em 12 horas
    if atual and (h > 48 or atual < g["pix"] or (atual == g["pix"] and h > 12)):
        estado["referencia"] = {"pix": atual, "quando": agora().isoformat(timespec="minutes")}


def avisar(itens: list[Item], estado: dict, ref: Optional[float]) -> int:
    """Manda os avisos de meta que ainda não saíram. Devolve quantos saíram."""
    enviados = 0
    candidatos = []
    for i in itens:
        if i.tipo == "post" and _idade_h(i.publicado) > POST_MAX_H:
            continue
        niv = nivel(i, ref)
        if niv:
            candidatos.append((i, niv))
    # primeiro as certas e as mais baratas: a repetição da mesma promoção em outro canal cai no silêncio
    ordem = {"certa": 0, "possivel": 1, "suspeita": 2}
    # com preço igual (até R$ 2), o combo na frente do celular sozinho
    candidatos.sort(key=lambda c: (ordem[c[1]], c[0].tipo != "loja", (c[0].pix or c[0].cartao or 9e9) - (2 if c[0].combo else 0)))
    for i, niv in candidatos:
        if _ja_avisado(estado, i, niv):
            continue
        if enviados >= 6:
            print("[a57] mais de 6 avisos nesta leitura; o resto fica para a próxima")
            break
        if notificar.enviar(mensagem_alerta(i, niv), silencioso=niv != "certa") or not config.TELEGRAM_BOT_TOKEN:
            enviados += 1
            agora_ = agora().isoformat(timespec="minutes")
            estado.setdefault("avisos", []).append({
                "nivel": niv, "tipo": i.tipo, "grupo": _grupo(i), "combo": i.combo, "loja": i.loja, "pix": i.pix,
                "cartao": i.cartao, "final": list(_finais(i)), "cupom": i.cupom, "conf": i.tipo != "loja" or confiavel(i),
                "url": i.url, "quando": agora_, "visto": agora_})
            print(f"[a57] aviso {niv}: {i.loja} {fmt_preco(i.pix)} / {fmt_preco(i.cartao)} {i.combo} {i.url}")
    return enviados


def atualizar_minimos(itens: list[Item], estado: dict) -> list[str]:
    """Atualiza o menor preço do celular sozinho (só vendedor conhecido) e devolve as linhas do aviso 📉."""
    minimo = estado.setdefault("minimo", {})
    linhas = []
    for grupo in ("aparelho",):
        g = [i for i in itens if i.tipo == "loja" and i.pix and _grupo(i) == grupo and confiavel(i)]
        if not g:
            continue
        i = min(g, key=lambda x: x.pix)
        m = minimo.get(grupo)
        if m and (i.pix > m["pix"] or (i.pix == m["pix"] and i.pix > m["avisado"] * (1 - QUEDA_MINIMA))):
            continue
        avisado = m["avisado"] if m else i.pix
        # quem já bateu a meta sai no 🎯; aqui só a queda que ainda não chegou lá
        if m and i.pix <= avisado * (1 - QUEDA_MINIMA):
            if not metas(i):
                linhas.append(f"{_precos(i)} (era {fmt_preco(avisado)}), {_link(i.url, i.loja)}")
            avisado = i.pix
        minimo[grupo] = {"pix": i.pix, "loja": i.loja, "quando": f"{agora():%d/%m %H:%M}", "avisado": avisado}
    return linhas


def combos_mais_baratos(itens: list[Item], estado: dict) -> list[tuple[str, Item, Optional[float]]]:
    """Os combos que ficaram mais baratos: (acessório, oferta, menor preço da semana ou None se não havia nenhum).

    Não há meta para combo. O estado guarda o menor preço de cada dia (loja conhecida ou postagem recente) e a comparação
    é com o menor dos últimos JANELA_COMBO_D dias. O que está aqui só é gravado depois do envio (`gravar_combo`); o
    resto é gravado na hora."""
    primeira = "combos" not in estado
    combos = estado.setdefault("combos", {})
    if primeira:                              # começa dos preços de loja que o estado já conhece
        for i in _da_foto(estado):
            if i.combo and confiavel(i):
                gravar_combo(estado, _chave_combo(i), i)
    na_loja: dict[str, float] = {}
    for i in itens:
        if i.tipo == "loja" and i.combo and i.pix and confiavel(i):
            na_loja[_chave_combo(i)] = min(i.pix, na_loja.get(_chave_combo(i), 9e9))
    melhor: dict[str, Item] = {}
    for i in itens:
        if not i.combo or i.tipo == "comparador" or (i.tipo == "loja" and not (i.pix and confiavel(i))):
            continue
        k, p = _chave_combo(i), i.pix or i.cartao
        if i.tipo == "post" and (_idade_h(i.publicado) > POST_MAX_H or not i.capacidade_ok
                                 or {"plano de troca", "primeira compra", "conta nova"} & set(i.condicao)):
            continue
        if i.tipo == "post" and metas(i) and p < na_loja.get(k, 0) * FRACAO_ERRO:
            continue                          # sai no 🎯, mas deve ser erro do canal: não serve de comparação
        if k not in melhor or (p, i.tipo != "loja") < (melhor[k].pix or melhor[k].cartao, melhor[k].tipo != "loja"):
            melhor[k] = i
    limite = (agora() - timedelta(days=JANELA_COMBO_D)).date().isoformat()
    for k in combos:
        combos[k] = {d: v for d, v in combos[k].items() if d > limite}
    novos = []
    for k, i in sorted(melhor.items(), key=lambda x: x[1].pix or x[1].cartao):
        p, menor = i.pix or i.cartao, min((combos.get(k) or {}).values(), default=None)
        if menor and p <= menor * (1 - QUEDA_MINIMA):
            novos.append((k, i, menor))
        elif not menor and not primeira and i.tipo == "post" and k not in GENERICOS:
            novos.append((k, i, None))
        else:                                 # queda pequena não vira comparação: assim várias seguidas se somam
            gravar_combo(estado, k, i, max(p, menor or p))
    return novos


def _chave_combo(i: Item) -> str:
    return " + ".join(_acessorios(i.combo))


def gravar_combo(estado: dict, k: str, i: Item, preco: Optional[float] = None) -> None:
    """Anota o menor preço de hoje deste combo."""
    dias, hoje, p = estado["combos"].setdefault(k, {}), agora().date().isoformat(), preco or i.pix or i.cartao
    dias[hoje] = min(p, dias.get(hoje, p))


def mensagem_combos(novos: list[tuple[str, Item, Optional[float]]], itens: Iterable[Item] = ()) -> str:
    L = ["🎁 <b>Combo do Galaxy A57 128GB " + ("mais barato" if any(n[2] for n in novos) else "em oferta") + "</b>"]
    for k, i, antes in novos:
        por = _vendido_por(i)
        na_loja = min((x.pix for x in itens if x.tipo == "loja" and x.pix and x is not i and confiavel(x)
                       and _chave_combo(x) == k), default=None)
        compara = ([f"Menor preço da semana antes: {fmt_preco(antes)}"] if antes else
                   [f"Menor preço nas lojas: {fmt_preco(na_loja)}"] if na_loja else [])
        L += ["", f"<b>+ {_e(_nome_combo(i))}</b>", _precos(i), *compara,
              f"🏬 {_e(i.loja if i.loja != '?' else 'loja não identificada')}" + (f", vendido por {_e(por)}" if por else "")]
        L += _como_chegar_no_preco(i) + [f"🔎 {_e(n[0].upper() + n[1:])}." for n in duvidas(i)]
        if i.valor_acessorio and i.cartao and i.cartao > i.valor_acessorio:
            L.append(f"Descontando o acessório ({_curto(i.valor_acessorio)} sozinho), o celular sai por "
                     f"{_curto(i.cartao - i.valor_acessorio)} no cartão")
        if i.tipo == "post":
            L.append(f"📣 {_e(_origem(i))}, {_quando(i.publicado)}: confira na loja o preço final e quem vende")
            L.append(" · ".join(([_link(i.link_loja, "🛒 abrir na loja")] if i.link_loja else []) +
                                [_link(i.url, "ver a postagem")]))
        else:
            L.append(_link(i.url, "🛒 abrir na loja"))
    return "\n".join(L)


def avisar_combos(itens: list[Item], estado: dict, ref: Optional[float]) -> int:
    """🎁 sem som para os combos que ficaram mais baratos. O que já saiu no 🎯/🟡 só atualiza a comparação."""
    novos = combos_mais_baratos(itens, estado)
    fora = [n for n in novos if not nivel(n[1], ref)][:5]
    if fora and not notificar.enviar(mensagem_combos(fora, itens), silencioso=True, limite=LIMITE_BRUTO) and config.TELEGRAM_BOT_TOKEN:
        return 0                              # não saiu: a próxima leitura tenta de novo
    for k, i, antes in novos:
        if (k, i, antes) in fora or nivel(i, ref):
            gravar_combo(estado, k, i)
    for _, i, _ in fora:
        print(f"[a57] combo mais barato: {i.combo} {i.loja} {fmt_preco(i.pix or i.cartao)} {i.url}")
    return len(fora)


def foto(itens: list[Item]) -> list[dict]:
    """O menor preço por loja e combo, para o arquivo público de estado (muda só quando um preço muda)."""
    lojas = [i for i in itens if i.tipo == "loja" and i.pix and not reprovado(i)]
    sel = _melhores(lojas, lambda i: i.pix, lambda i: (i.loja, tuple(_acessorios(i.combo))), 40)
    return [{"loja": i.loja, "grupo": _grupo(i), "combo": i.combo, "pix": i.pix, "cartao": i.cartao,
             "parcelas": i.parcelas, "sem_juros": i.sem_juros, "vendedor": i.vendedor, "vendedor_id": i.vendedor_id,
             "url": i.url} for i in sel]


def _da_foto(estado: dict) -> list[Item]:
    """As ofertas de loja da última leitura publicada, para o resumo quando nenhuma loja responde."""
    return [Item("guardado", "loja", x["loja"], "", x["url"], x["url"], pix=x["pix"], cartao=x.get("cartao"),
                 parcelas=x.get("parcelas"), sem_juros=x.get("sem_juros"), vendedor=x.get("vendedor") or "",
                 vendedor_id=x.get("vendedor_id") or "", combo=x.get("combo") or []) for x in estado.get("ofertas") or []]


def resumir(itens: list[Item], estado: dict, falhas: list[str], esperar: bool) -> bool:
    """Manda o resumo. Sem nenhum preço de loja, espera (`esperar`) ou usa a última leitura publicada."""
    antigas = not any(i.tipo == "loja" and i.pix for i in itens)
    if antigas and esperar:
        print("[a57] nenhuma loja respondeu: o resumo fica para a próxima leitura")
        return False
    if antigas:
        itens = itens + _da_foto(estado)
    return (notificar.enviar(mensagem_resumo(itens, estado, falhas, antigas), limite=LIMITE_BRUTO)
            or not config.TELEGRAM_BOT_TOKEN)


def so_resumo() -> int:
    """Pedido avulso do resumo, com o monitor no ar: não avisa metas nem mexe no estado (o laço cuida disso)."""
    itens, _, falhas = coletar({})
    return 0 if resumir(itens, _ler_estado(), falhas, esperar=False) else 1


def rodar(forcar: bool = False) -> int:
    estado, tmp = _ler_estado(), _ler(ARQ_TEMP)
    itens, lidas, falhas = coletar(tmp)
    if not lidas:
        tmp["sem_nada"] = tmp.get("sem_nada", 0) + 1
        print(f"[a57] nenhuma fonte respondeu ({tmp['sem_nada']} leituras seguidas)")
        if tmp["sem_nada"] == 12:
            notificar.enviar("⚠️ Monitor do Galaxy A57: nenhuma loja ou canal responde há cerca de uma hora. Continuo "
                             "tentando.", silencioso=True)
        _gravar(ARQ_TEMP, tmp)
        return 1
    tmp["sem_nada"] = 0
    _gravar(ARQ_TEMP, tmp)

    estado.setdefault("inicio", f"{agora():%d/%m}")
    estado["avisos"] = [a for a in estado.get("avisos") or [] if _idade_h(a.get("visto")) <= 72]
    guardar_referencia(itens, estado)
    avisar(itens, estado, _referencia(itens, estado))
    if "combos" in estado or "Magazine Luiza" not in falhas:       # a 1ª comparação precisa da loja que mais vende combos
        avisar_combos(itens, estado, _referencia(itens, estado))
    estado["minimo"] = {k: v for k, v in (estado.get("minimo") or {}).items() if k == "aparelho"}   # os combos têm lista própria
    antes = {k: v["avisado"] for k, v in estado["minimo"].items()}
    linhas = atualizar_minimos(itens, estado)
    if linhas and not notificar.enviar("📉 <b>Galaxy A57 128GB: o menor preço caiu</b>\n" + "\n".join(linhas),
                                       silencioso=True) and config.TELEGRAM_BOT_TOKEN:
        for k, v in antes.items():       # não saiu: a próxima leitura tenta de novo
            estado["minimo"][k]["avisado"] = v

    hoje = agora().date().isoformat()
    resumo = estado.get("resumo") or {}
    na_hora = HORA_RESUMO >= 0 and agora().hour >= HORA_RESUMO and resumo.get("dia") != hoje
    if forcar or not resumo or na_hora:
        if resumir(itens, estado, falhas, esperar=not forcar and agora().hour <= HORA_RESUMO):
            estado["resumo"] = {"dia": hoje, "quando": agora().isoformat(timespec="minutes")}
            print("[a57] resumo enviado" + ("" if config.TELEGRAM_BOT_TOKEN else " (só no console)"))
    estado["ofertas"] = foto(itens) or estado.get("ofertas") or []
    _gravar(ARQ_ESTADO, estado)
    return 0


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--forcar", action="store_true", help="envia o resumo agora")
    ap.add_argument("--so-resumo", action="store_true", help="só envia o resumo, sem avisos e sem gravar o estado")
    a = ap.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(so_resumo() if a.so_resumo else rodar(forcar=a.forcar))


if __name__ == "__main__":
    main()
