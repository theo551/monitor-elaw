# -*- coding: utf-8 -*-
"""Alerta do robô (roda só enquanto o robô está ligado; não entra no eLaw).

O robô grava na variável ROBO_TRAVADO o horário do último progresso, quando fica sem progresso (sem ler a tabela ou sem
tratar nada com trabalho na fila por 10 min), e "0" quando volta ao normal. Aqui só se avisa no
Telegram: uma vez quando trava e uma vez quando volta. Nada de dados no registro público."""
import json, os, time, urllib.parse, urllib.request

ARQ_CHAT = "estado/chat.txt"
ARQ_ALERTA = "estado/alerta_robo.txt"      # horário do travamento já avisado


def _tg(metodo, dados=None):
    url = f"https://api.telegram.org/bot{os.environ['TELEGRAM_TOKEN']}/{metodo}"
    corpo = urllib.parse.urlencode(dados).encode() if dados else None
    with urllib.request.urlopen(urllib.request.Request(url, data=corpo), timeout=20) as r:
        return json.loads(r.read().decode())


def chat():
    c = os.environ.get("TELEGRAM_CHAT", "")
    if c:
        return c
    try:
        return open(ARQ_CHAT, encoding="utf-8").read().strip()
    except OSError:
        return ""


def enviar(texto):
    c = chat()
    if not os.environ.get("TELEGRAM_TOKEN") or not c:
        print("Telegram: não configurado")
        return False
    try:
        _tg("sendMessage", {"chat_id": c, "text": texto})
        print("Telegram: aviso enviado")
        return True
    except Exception:
        print("Telegram: falhou ao enviar")
        return False


def main():
    travado = (os.environ.get("ROBO_TRAVADO") or "0").strip()
    try:
        avisado = open(ARQ_ALERTA, encoding="utf-8").read().strip()
    except OSError:
        avisado = ""
    if travado not in ("", "0"):
        if avisado == travado:
            print("Robô travado: já avisado")
            return
        minutos = max(10, int((time.time() - int(travado)) / 60))
        if enviar(f"⚠️ Robô ELAW sem progresso há cerca de {minutos} min (ligado, mas não está tratando "
                  "nem lendo a tabela). Ele tenta se recuperar sozinho; se continuar, desligue e ligue o robô."):
            os.makedirs("estado", exist_ok=True)
            with open(ARQ_ALERTA, "w", encoding="utf-8") as f:
                f.write(travado)
    elif avisado:
        if enviar("✅ Robô ELAW voltou a trabalhar normalmente."):
            os.remove(ARQ_ALERTA)
    else:
        print("Robô trabalhando normalmente")


if __name__ == "__main__":
    main()
