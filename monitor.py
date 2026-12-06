# -*- coding: utf-8 -*-
"""Monitor (só leitura): entra no sistema, olha a tabela do nome configurado e avisa no Telegram.
Nunca trata nada. Endereço, nome procurado, usuário e senha vêm dos segredos do GitHub.
O registro (log) público não mostra nenhum dado: só se a verificação deu certo ou não."""
import asyncio, hashlib, json, os, re, sys, time, urllib.error, urllib.parse, urllib.request
from playwright.async_api import async_playwright

URL_BASE = os.environ.get("ELAW_URL", "").rstrip("/")
CLIENTE = os.environ.get("CLIENTE", "")

JS_ESTADO = r"""
() => {
  if (document.readyState !== 'complete') return 'CARREGANDO';
  const gira = [...document.querySelectorAll('img')].some(i =>
      /carregando|loading/i.test((i.alt || '') + (i.title || '') + (i.getAttribute('src') || '')) &&
      i.offsetParent !== null && getComputedStyle(i).visibility !== 'hidden');
  if (gira) return 'CARREGANDO';
  const b = [...document.querySelectorAll('.blockUI.blockMsg, .blockUI.blockOverlay')]
            .some(e => e.offsetWidth > 0 && e.offsetHeight > 0 && getComputedStyle(e).display !== 'none');
  return b ? 'PROCESSANDO' : 'LIVRE';
}"""

JS_TABELA = r"""
() => {
  const n = s => parseInt((s || '').trim(), 10) || 0;
  return [...document.querySelectorAll('div#diariosList table.table-hover tbody tr')].map(tr => {
    const c = [...tr.querySelectorAll('td')];
    if (c.length < 7) return null;
    return {data: c[0].innerText.trim(), nome: c[1].innerText.trim(), diario: c[2].innerText.trim(),
            provaveis: n(c[4].innerText), remota: n(c[6].innerText)};
  }).filter(Boolean);
}"""


async def livre(pg, limite=60):
    t = time.monotonic()
    while time.monotonic() - t < limite:
        try:
            if await pg.evaluate(JS_ESTADO) == "LIVRE":
                return True
        except Exception:
            pass
        await asyncio.sleep(0.5)
    return False


async def login(pg, usuario, senha):
    await pg.goto(URL_BASE + "/", wait_until="domcontentloaded")
    await pg.get_by_text("Logar com credenciais da Elaw").click()
    senha_campo = pg.locator("input#Senha")
    await senha_campo.wait_for(state="visible")
    await pg.locator("input#Email:visible, input[name='Email']:visible, input[type='email']:visible").first.fill(usuario)
    await senha_campo.fill(senha)
    botao = pg.locator("button:visible").filter(has_text=re.compile("Entrar", re.I))
    if await botao.count():
        await botao.first.click()
    else:
        await senha_campo.press("Enter")
    t = time.monotonic()
    while time.monotonic() - t < 120:
        if await pg.get_by_text("Visão Publicação/Intimação").count():
            return "OK"
        if await pg.get_by_text(re.compile("Credenciais inv[aá]lidas", re.I)).count():
            return "CREDENCIAIS INVÁLIDAS"
        if await pg.locator("input#NovaSenha:visible").count():
            return "PEDIU TROCA DE SENHA"
        await asyncio.sleep(1)
    return "NÃO CONCLUIU EM 120 s"


async def ler(pg, situacao):
    valor = {"Pendente": "Pendente", "Em Atraso": "EmAtraso"}[situacao]
    radio = pg.locator(f"input[type=radio][value='{valor}']").first
    if not await radio.is_checked():
        await radio.check(force=True)
    await livre(pg)
    await pg.locator("#FiltroHomePublicacaoNomeEncontrado, input[name='FiltroHomePublicacaoNomeEncontrado']").first.fill(CLIENTE)
    await pg.get_by_role("button", name="Filtrar").click()
    await asyncio.sleep(1)
    await livre(pg)
    linhas = []
    for _ in range(50):
        linhas += [l for l in await pg.evaluate(JS_TABELA) if CLIENTE.upper() in l["nome"].upper()]
        prox = pg.locator("div#diariosList a[title='Ir para página seguinte']")
        if not await prox.count() or not await prox.first.is_visible():
            break
        await prox.first.click()
        await asyncio.sleep(0.5)
        await livre(pg)
    return linhas


async def main():
    usuario, senha = os.environ.get("ELAW_USUARIO", ""), os.environ.get("ELAW_SENHA", "")
    if not usuario or not senha or not URL_BASE or not CLIENTE:
        print("Falta cadastrar segredos (ELAW_URL, ELAW_CLIENTE, ELAW_USUARIO, ELAW_SENHA).")
        sys.exit(2)
    async with async_playwright() as p:
        nav = await p.chromium.launch()
        pg = await nav.new_page(viewport={"width": 1400, "height": 850}, locale="pt-BR",
                                timezone_id="America/Fortaleza",
                                user_agent=("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                                            "Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0"))
        r = await login(pg, usuario, senha)
        if r != "OK":
            telegram(f"⚠️ Monitor: o login não funcionou ({r}).")
            print("Login: falhou")
            sys.exit(1)
        print("Login: ok")
        await livre(pg)
        await pg.goto(URL_BASE + "/main", wait_until="domcontentloaded")
        await livre(pg)
        if not await pg.locator("#FiltroHomePublicacaoNomeEncontrado").count():
            await pg.get_by_text("Visão Publicação/Intimação").first.click()   # abre a aba da tabela de diários
            await asyncio.sleep(2)
            await livre(pg)
        try:
            await pg.locator("input[type=radio][value='Pendente']").first.wait_for(state="attached", timeout=30000)
        except Exception:
            pass

        total, linhas_todas = 0, []
        for sit in ("Em Atraso", "Pendente"):
            try:
                linhas = await ler(pg, sit)
            except Exception as e:
                print("Leitura da tabela: falhou")
                sys.exit(1)
            for l in linhas:
                total += l["provaveis"] + l["remota"]
                linhas_todas.append({**l, "situacao": sit})
        print("Leitura da tabela: ok")
        await nav.close()
    avisar(total, linhas_todas)


ARQ_CHAT = "estado/chat.txt"


def _tg(metodo, dados=None):
    tok = os.environ.get("TELEGRAM_TOKEN", "")
    corpo = urllib.parse.urlencode(dados).encode() if dados else None
    with urllib.request.urlopen(f"https://api.telegram.org/bot{tok}/{metodo}", corpo, timeout=20) as r:
        return json.loads(r.read().decode())


def chat_id():
    """Conversa do dono do bot: segredo TELEGRAM_CHAT, ou a primeira pessoa que mandou mensagem ao bot
    (guardada e travada depois disso). Nunca vai para o registro."""
    c = os.environ.get("TELEGRAM_CHAT", "")
    if c:
        return c
    try:
        with open(ARQ_CHAT, encoding="utf-8") as f:
            c = f.read().strip()
        if c:
            return c
    except OSError:
        pass
    try:
        msgs = _tg("getUpdates").get("result", [])
        print(f"Telegram: {len(msgs)} mensagem(ns) recebida(s) pelo bot")
        for m in msgs:
            ch = (m.get("message") or {}).get("chat", {})
            if ch.get("type") == "private":
                c = str(ch["id"])
                os.makedirs("estado", exist_ok=True)
                with open(ARQ_CHAT, "w", encoding="utf-8") as f:
                    f.write(c)
                return c
    except urllib.error.HTTPError as e:
        print(f"Telegram: chave do bot recusada (erro {e.code})")
    except Exception as e:
        print(f"Telegram: erro {type(e).__name__}")
    return ""


def telegram(texto):
    if not os.environ.get("TELEGRAM_TOKEN", ""):
        print("Telegram: não configurado")
        return
    chat = chat_id()
    if not chat:
        print("Telegram: mande uma mensagem para o bot primeiro")
        return
    try:
        _tg("sendMessage", {"chat_id": chat, "text": texto})
        print("Telegram: aviso enviado")
    except Exception:
        print("Telegram: falhou ao enviar")


def avisar(total, linhas):
    """Só avisa quando aparece coisa nova (linha nova ou total maior que na última verificação)."""
    arq = "estado/ultimo.json"
    try:
        with open(arq, encoding="utf-8") as f:
            antes = json.load(f)
    except Exception:
        antes = {"total": 0, "chaves": []}
    # guarda só "impressões digitais" das linhas, nunca os dados em si
    chaves = sorted(hashlib.sha256(f"{l['situacao']}|{l['data']}|{l['diario']}".encode()).hexdigest()[:16]
                    for l in linhas)
    novas = [c for c in chaves if c not in antes.get("chaves", [])]
    if os.environ.get("EVENTO") == "workflow_dispatch":
        telegram(f"✅ Monitor funcionando. Agora: {total} publicação(ões) de {CLIENTE} aguardando tratamento.")
    if total and (novas or total > antes.get("total", 0)):
        corpo = "\n".join(f"• {l['diario']} ({l['data']}, {l['situacao']}): {l['provaveis'] + l['remota']}"
                           for l in linhas[:15])
        telegram(f"📢 eLaw – {CLIENTE}: {total} publicação(ões) aguardando tratamento\n{corpo}")
    else:
        print("Nada novo")
    os.makedirs("estado", exist_ok=True)
    with open(arq, "w", encoding="utf-8") as f:
        json.dump({"total": total, "chaves": chaves}, f)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except SystemExit:
        raise
    except BaseException as e:                     # nada de detalhes no registro público
        print(f"Erro: {type(e).__name__}")
        sys.exit(1)
