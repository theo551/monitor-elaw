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
        try:
            nav = await p.chromium.launch(channel="chrome")   # Chrome que já vem no servidor do GitHub
        except Exception:
            import subprocess                                  # reserva: baixa o Chromium só se precisar
            subprocess.run([sys.executable, "-m", "playwright", "install", "chromium"],
                           capture_output=True, timeout=300)
            nav = await p.chromium.launch()
        pg = await nav.new_page(viewport={"width": 1400, "height": 850}, locale="pt-BR",
                                timezone_id="America/Fortaleza",
                                user_agent=("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                                            "Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0"))
        r = await login(pg, usuario, senha)
        if r != "OK":
            problema(f"⚠️ Monitor: o login não funcionou ({r}). "
                     "Se a senha do eLaw mudou, atualize também o segredo ELAW_SENHA no GitHub.")
            print("Login: falhou")
            sys.exit(0)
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
                problema("⚠️ Monitor: entrou no eLaw mas não conseguiu ler a tabela.")
                sys.exit(0)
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
        return True
    except Exception as e:
        print(f"Telegram: falhou ao enviar ({getattr(e, 'code', type(e).__name__)})")
        return False


ARQ_PROBLEMA = "estado/problema.txt"


def problema(texto):
    """Avisa um problema UMA vez só (não repete a cada 15 min); volta a avisar depois que tudo normalizar."""
    if os.path.exists(ARQ_PROBLEMA):
        return
    telegram(texto)
    os.makedirs("estado", exist_ok=True)
    with open(ARQ_PROBLEMA, "w", encoding="utf-8") as f:
        f.write("1")


def manter_ativo():
    """Repositório público: o GitHub desliga o agendamento após 60 dias sem atividade.
    Uma vez por mês registra a data num arquivo (sem nenhum dado) para manter o agendamento vivo."""
    import datetime, subprocess
    mes = datetime.date.today().strftime("%Y-%m")
    try:
        with open("ativo.txt", encoding="utf-8") as f:
            if f.read().strip() == mes:
                return
    except OSError:
        pass
    try:
        with open("ativo.txt", "w", encoding="utf-8") as f:
            f.write(mes + "\n")
        cmd = ["git", "-c", "user.name=github-actions[bot]",
               "-c", "user.email=41898282+github-actions[bot]@users.noreply.github.com"]
        subprocess.run(cmd + ["add", "ativo.txt"], check=True, capture_output=True)
        subprocess.run(cmd + ["commit", "-m", f"manter ativo {mes}"], check=True, capture_output=True)
        subprocess.run(["git", "push"], check=True, capture_output=True)
        print("Manutenção mensal: ok")
    except Exception:
        print("Manutenção mensal: falhou")


def avisar(total, linhas):
    """Só avisa quando aparece coisa nova: linha nova, total maior ou QUALQUER coluna de qualquer linha maior
    (Prováveis ou Remota) que na última verificação. Assim, alguém tratar numa coluna não esconde
    publicações novas que chegaram em outra."""
    arq = "estado/ultimo.json"
    try:
        with open(arq, encoding="utf-8") as f:
            antes = json.load(f)
    except Exception:
        antes = {"total": 0, "chaves": [], "colunas": {}}
    # guarda só "impressões digitais" das linhas e as contagens, nunca os dados em si
    colunas = {}
    for l in linhas:
        c = hashlib.sha256(f"{l['situacao']}|{l['data']}|{l['diario']}".encode()).hexdigest()[:16]
        atual = colunas.setdefault(c, {"p": 0, "r": 0})
        atual["p"] += l["provaveis"]
        atual["r"] += l["remota"]
    chaves = sorted(colunas)
    novas = [c for c in chaves if c not in antes.get("chaves", [])]
    ant_col = antes.get("colunas") or {}
    subiu = [c for c in chaves if c in ant_col and
             (colunas[c]["p"] > ant_col[c].get("p", 0) or colunas[c]["r"] > ant_col[c].get("r", 0))]
    try:
        os.remove(ARQ_PROBLEMA)                 # tudo normal de novo
    except OSError:
        pass
    # O robô trabalhou desde a última verificação (o monitor ficou de fora): o que está na tabela agora
    # é o que o robô deixou (adiados para a equipe). Só registra como ponto de partida, sem alarme.
    marca = "estado/robo_trabalhou.txt"
    if os.path.exists(marca):
        os.makedirs("estado", exist_ok=True)
        with open(arq, "w", encoding="utf-8") as f:
            json.dump({"total": total, "chaves": chaves, "colunas": colunas}, f)
        try:
            os.remove(marca)
        except OSError:
            pass
        if total:
            telegram(f"🤖 Robô terminou. Ficaram {total} publicação(ões) de {CLIENTE} na tabela "
                     "(adiadas para a equipe). A partir de agora aviso só o que entrar de novo.")
        print("Robô trabalhou: tabela registrada como ponto de partida")
        return
    # disparo manual: confirma no Telegram, no máximo 1 vez a cada 12 h
    # (o disparo automático de 15 em 15 min também chega como manual)
    if os.environ.get("EVENTO") == "workflow_dispatch":
        arq_teste = os.path.join("estado", "teste.txt")
        try:
            ultimo = float(open(arq_teste).read())
        except Exception:
            ultimo = 0
        if time.time() - ultimo > 12 * 3600:
            # só conta como enviado se chegou (se falhar, tenta de novo na próxima verificação)
            if telegram(f"✅ Monitor funcionando. Agora: {total} publicação(ões) de {CLIENTE} aguardando tratamento."):
                os.makedirs("estado", exist_ok=True)
                with open(arq_teste, "w") as f:
                    f.write(str(time.time()))
    if total and (novas or subiu or total > antes.get("total", 0)):
        corpo = "\n".join(f"• {l['diario']} ({l['data']}, {l['situacao']}): {l['provaveis'] + l['remota']}"
                           for l in linhas[:15])
        telegram(f"📢 eLaw – {CLIENTE}: {total} publicação(ões) aguardando tratamento\n{corpo}")
    else:
        print("Nada novo")
    os.makedirs("estado", exist_ok=True)
    with open(arq, "w", encoding="utf-8") as f:
        json.dump({"total": total, "chaves": chaves, "colunas": colunas}, f)


ARQ_FALHAS = "estado/falhas.txt"


def motivo(e):
    """Motivo curto, sem endereço nem dados (o registro é público)."""
    m = re.search(r"net::ERR_[A-Z_]+", str(e))
    if m:
        return m.group(0)
    if "Timeout" in type(e).__name__ or "Timeout" in str(e)[:200]:
        return "tempo esgotado"
    return type(e).__name__


def falhas(n=None):
    try:
        atual = int(open(ARQ_FALHAS).read())
    except Exception:
        atual = 0
    if n is None:
        return atual
    os.makedirs("estado", exist_ok=True)
    with open(ARQ_FALHAS, "w") as f:
        f.write(str(n))


if __name__ == "__main__":
    manter_ativo()
    # eLaw instável (madrugada, manutenção, rede): tenta 2 vezes; só avisa no Telegram depois de
    # 3 verificações seguidas sem conseguir (45 min). Termina sem "falha" para o GitHub não mandar e-mail.
    erro = None
    for tentativa in (1, 2):
        try:
            asyncio.run(main())
            erro = None
            break
        except SystemExit:
            raise
        except BaseException as e:                 # nada de detalhes no registro público
            erro = e
            print(f"Tentativa {tentativa}: eLaw não respondeu ({motivo(e)})")
            if tentativa == 1:
                time.sleep(30)
    if erro is None:
        if falhas():
            falhas(0)
    else:
        n = falhas() + 1
        falhas(n)
        if n >= 3:
            problema("⚠️ Monitor: o eLaw não respondeu em 3 verificações seguidas (45 min). "
                     "Pode ser instabilidade do site. Aviso de novo quando voltar ao normal e falhar outra vez.")
        sys.exit(0)
