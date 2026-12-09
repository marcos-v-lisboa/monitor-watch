#!/usr/bin/env python3
"""
Busca autônoma de ofertas do HUAWEI WATCH GT 7 Pro 46mm no Mercado Livre
e na Amazon Brasil. Avisa no celular (ntfy.sh e/ou Telegram) quando houver
anúncio abaixo do limite. Só usa a biblioteca padrão do Python 3.8+.

Variáveis de ambiente:
  LIMITE            preço limite em reais (padrão 1600)
  MIN_PRECO         ignora anúncios abaixo disso, para descartar
                    pulseiras/películas (padrão 800)
  BUSCA             texto da busca (padrão "huawei watch gt 7 pro 46mm")
  NTFY_TOPIC        tópico do ntfy.sh
  TELEGRAM_TOKEN / TELEGRAM_CHAT_ID   alternativa ao ntfy
  ML_CLIENT_ID / ML_CLIENT_SECRET     credenciais do app no Mercado Livre
                    (recomendado: a API de busca costuma exigir token)
  ACEITAR_USADOS    "1" para incluir usados/recondicionados (padrão: só novos)

Uso:
  python3 monitor_ofertas.py --dry     # mostra o que achou, sem notificar
  python3 monitor_ofertas.py --teste   # envia um alerta de teste
  python3 monitor_ofertas.py           # busca e notifica
"""
import html as htmllib
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

LIMITE = float(os.getenv("LIMITE", "1600"))
MIN_PRECO = float(os.getenv("MIN_PRECO", "800"))
BUSCA = os.getenv("BUSCA", "huawei watch gt 7 pro 46mm")
NTFY_TOPIC = os.getenv("NTFY_TOPIC", "").strip()
TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()
ML_CLIENT_ID = os.getenv("ML_CLIENT_ID", "").strip()
ML_CLIENT_SECRET = os.getenv("ML_CLIENT_SECRET", "").strip()
ACEITAR_USADOS = os.getenv("ACEITAR_USADOS", "0") == "1"
ESTADO = Path(os.getenv("ESTADO_ARQ", str(Path(__file__).with_name("estado_ofertas.json"))))

HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"),
    "Accept-Language": "pt-BR,pt;q=0.9",
}

# O título precisa ser do modelo certo...
RE_MODELO = re.compile(r"gt\s*-?\s*7\s*-?\s*pro", re.I)
RE_46 = re.compile(r"46\s*mm", re.I)
# ...e não pode ser acessório
RE_ACESSORIO = re.compile(
    r"pulseira|película|pelicula|capa\b|capinha|carregador|cabo\b|case\b|"
    r"protetor|suporte|strap|band\b|vidro|base de carga|kit de|refil",
    re.I,
)


def titulo_valido(titulo):
    if not RE_MODELO.search(titulo) or RE_ACESSORIO.search(titulo):
        return False
    # Se o título cita o tamanho, tem que ser 46mm (descarta o 41mm)
    if re.search(r"\b41\s*mm", titulo, re.I) and not RE_46.search(titulo):
        return False
    return True


def http(url, headers=None, data=None, timeout=30):
    req = urllib.request.Request(url, headers={**HEADERS, **(headers or {})}, data=data)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode(r.headers.get_content_charset() or "utf-8", errors="replace")


def brl(txt):
    txt = txt.replace("R$", "").replace("\xa0", "").replace(" ", "").strip()
    if "," in txt:
        txt = txt.replace(".", "").replace(",", ".")
    try:
        return float(txt)
    except ValueError:
        return None


# ---------------------------------------------------------------- Mercado Livre
def ml_token():
    if not (ML_CLIENT_ID and ML_CLIENT_SECRET):
        return None
    dados = urllib.parse.urlencode({
        "grant_type": "client_credentials",
        "client_id": ML_CLIENT_ID,
        "client_secret": ML_CLIENT_SECRET,
    }).encode()
    resp = http("https://api.mercadolibre.com/oauth/token", data=dados,
                headers={"Content-Type": "application/x-www-form-urlencoded"})
    return json.loads(resp)["access_token"]


def buscar_mercadolivre():
    achados = []
    try:
        token = ml_token()
        hdr = {"Authorization": f"Bearer {token}"} if token else {}
        url = ("https://api.mercadolibre.com/sites/MLB/search?"
               + urllib.parse.urlencode({"q": BUSCA, "limit": 50}))
        dados = json.loads(http(url, headers=hdr))
    except urllib.error.HTTPError as e:
        dica = ""
        if e.code in (401, 403):
            dica = (" -> a API pede token. Crie um app grátis em "
                    "developers.mercadolivre.com.br e defina ML_CLIENT_ID/ML_CLIENT_SECRET.")
        print(f"[Mercado Livre] erro HTTP {e.code}{dica}")
        return achados
    except Exception as e:
        print(f"[Mercado Livre] erro: {e}")
        return achados

    for it in dados.get("results", []):
        if it.get("currency_id") not in (None, "BRL"):
            continue
        if not ACEITAR_USADOS and it.get("condition") not in (None, "new"):
            continue
        achados.append({
            "id": f"ML-{it['id']}", "loja": "Mercado Livre",
            "titulo": it.get("title", ""), "preco": float(it.get("price") or 0),
            "url": it.get("permalink", ""),
        })
    return achados


# ----------------------------------------------------------------------- Amazon
def buscar_amazon():
    achados = []
    url = "https://www.amazon.com.br/s?" + urllib.parse.urlencode({"k": BUSCA})
    try:
        pagina = http(url)
    except Exception as e:
        print(f"[Amazon] erro: {e}")
        return achados
    if "captcha" in pagina.lower() or "api-services-support" in pagina.lower():
        print("[Amazon] bloqueou a requisição automática (captcha). "
              "Tente de outra rede/horário ou use o link direto no monitor_preco.py.")
        return achados

    blocos = pagina.split('data-component-type="s-search-result"')[1:]
    for b in blocos:
        asin = re.search(r'data-asin="([A-Z0-9]{10})"', b)
        h2 = re.search(r"<h2[^>]*>(.*?)</h2>", b, re.S)
        preco = re.search(r'class="a-offscreen">\s*R\$\s*([\d.,]+)', b)
        if not (asin and h2 and preco):
            continue
        titulo = htmllib.unescape(re.sub(r"<[^>]+>", "", h2.group(1))).strip()
        p = brl(preco.group(1))
        if p:
            achados.append({
                "id": f"AMZ-{asin.group(1)}", "loja": "Amazon",
                "titulo": titulo, "preco": p,
                "url": f"https://www.amazon.com.br/dp/{asin.group(1)}",
            })
    return achados


# --------------------------------------------------------------------- Alertas
def notificar(titulo, msg, url=None):
    enviou = False
    if NTFY_TOPIC:
        req = urllib.request.Request(
            f"https://ntfy.sh/{NTFY_TOPIC}", data=msg.encode("utf-8"),
            headers={"Title": titulo.encode("ascii", "ignore").decode(),
                     "Priority": "high", "Tags": "watch,moneybag",
                     **({"Click": url} if url else {})})
        urllib.request.urlopen(req, timeout=30).read()
        enviou = True
    if TELEGRAM_TOKEN and TELEGRAM_CHAT_ID:
        corpo = json.dumps({"chat_id": TELEGRAM_CHAT_ID, "text": f"{titulo}\n{msg}"}).encode()
        req = urllib.request.Request(
            f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage",
            data=corpo, headers={"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=30).read()
        enviou = True
    if not enviou:
        print("Nenhum canal configurado (NTFY_TOPIC ou TELEGRAM_*).")
    return enviou


def carregar_estado():
    try:
        return json.loads(ESTADO.read_text())
    except Exception:
        return {}


def main():
    if "--teste" in sys.argv:
        notificar("Teste do monitor", "Alerta de teste do monitor de ofertas.")
        return
    dry = "--dry" in sys.argv

    todos = buscar_mercadolivre() + buscar_amazon()
    print(f"{len(todos)} anúncios retornados pelas buscas")

    validos = [a for a in todos if titulo_valido(a["titulo"]) and a["preco"] >= MIN_PRECO]
    validos.sort(key=lambda a: a["preco"])
    print(f"{len(validos)} parecem ser o relógio certo (>= R$ {MIN_PRECO:,.0f}):")
    for a in validos[:10]:
        print(f"  R$ {a['preco']:>9,.2f}  [{a['loja']}] {a['titulo'][:70]}")

    estado = carregar_estado()
    novos = []
    for a in validos:
        if a["preco"] < LIMITE:
            ultimo = estado.get(a["id"])
            if ultimo is None or a["preco"] < ultimo:
                novos.append(a)
        else:
            estado.pop(a["id"], None)  # voltou a subir: permite novo alerta

    if not novos:
        print(f"Nada novo abaixo de R$ {LIMITE:,.2f}.")
    else:
        linhas = [f"R$ {a['preco']:,.2f} - {a['loja']}\n{a['titulo'][:80]}\n{a['url']}"
                  for a in novos[:5]]
        msg = f"Abaixo de R$ {LIMITE:,.2f}:\n\n" + "\n\n".join(linhas)
        print("\n" + msg)
        if not dry:
            notificar(f"{len(novos)} oferta(s) do Watch GT 7 Pro", msg, novos[0]["url"])
            for a in novos:
                estado[a["id"]] = a["preco"]

    if not dry:
        ESTADO.write_text(json.dumps(estado, indent=2))


if __name__ == "__main__":
    main()
