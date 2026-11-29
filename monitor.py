#!/usr/bin/env python3
"""Monitor de vagas da Pista de Gelo (Dia de Neve, Boa Vista).

Entra na API com seu CPF/senha, consulta todos os dias e turnos e avisa no
celular (ntfy.sh) quando um horário passa de "esgotado" para "com vagas".

Configuração (variáveis de ambiente ou arquivo .env ao lado do script):
  PISTA_USER    CPF (com ou sem pontuação)
  PISTA_PASS    senha do site
  NTFY_TOPIC    (opcional) tópico ntfy para aviso no celular
  SMTP_USER / SMTP_PASS / EMAIL_TO   (opcional) e-mail via Gmail (senha de app); EMAIL_TO padrão = SMTP_USER
  FAIL_ON_NEW=1 (opcional) termina com erro quando há vaga nova, para o GitHub avisar por e-mail
Opcionais:
  PISTA_EVENT_END   data final a consultar (padrão 2026-12-22)
  PISTA_PERIODS     ids de turno, separados por vírgula (padrão 1,2)
  PISTA_API         base da API (padrão https://pista-de-gelo-api.ae3tecnologia.cloud/api/v1)
  PISTA_DEBUG       1 para imprimir detalhes
"""
import json
import os
import smtplib
import ssl
import sys
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta
from email.message import EmailMessage
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
STATE_FILE = HERE / "state.json"
EVENT_ID = 1
TZ = ZoneInfo("America/Boa_Vista")
PERIOD_NAMES = {"1": "Tarde", "2": "Noite"}


def load_env():
    env_file = HERE / ".env"
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def fmt_cpf(raw):
    d = "".join(c for c in raw if c.isdigit())
    if len(d) != 11:
        return raw
    return f"{d[:3]}.{d[3:6]}.{d[6:9]}-{d[9:]}"


def http(method, url, body=None, token=None, timeout=20):
    headers = {"Accept": "application/json", "User-Agent": "pista-gelo-monitor/1.0"}
    # A API exige o "ambiente de acesso" (APP_API_ENVIRONMENT do config.json do site).
    # O nome exato do cabeçalho não é público; envia os nomes mais comuns.
    env_value = os.environ.get("PISTA_ENVIRONMENT", "web-public")
    names = ["X-Environment", "Environment", "X-Access-Environment", "Access-Environment",
             "X-Api-Environment", "X-App-Environment", "X-Ambiente", "Ambiente"]
    if os.environ.get("PISTA_ENV_HEADER"):
        names = [os.environ["PISTA_ENV_HEADER"]]
    for n in names:
        headers[n] = env_value
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode() or "null")


def login(api, user, password):
    payload = {"username": fmt_cpf(user), "password": password}
    resp = http("POST", f"{api}/auth/login", payload)
    return resp["data"]["access_token"]


def send_email(title, message):
    user, pwd = os.environ.get("SMTP_USER"), os.environ.get("SMTP_PASS")
    if not user or not pwd:
        return False
    msg = EmailMessage()
    msg["Subject"] = title
    msg["From"] = user
    msg["To"] = os.environ.get("EMAIL_TO") or user
    msg.set_content(message)
    host = os.environ.get("SMTP_HOST", "smtp.gmail.com")
    with smtplib.SMTP_SSL(host, 465, context=ssl.create_default_context(), timeout=30) as smtp:
        smtp.login(user, pwd)
        smtp.send_message(msg)
    return True


def notify(topic, title, message):
    sent = False
    try:
        sent = send_email(title, message) or sent
    except Exception as e:
        print(f"Falha ao enviar e-mail: {type(e).__name__}")
    if topic:
        try:
            req = urllib.request.Request(
                f"https://ntfy.sh/{topic}",
                data=message.encode("utf-8"),
                method="POST",
                headers={"Title": title.encode("ascii", "ignore").decode(), "Priority": "high", "Tags": "ice_skate"},
            )
            urllib.request.urlopen(req, timeout=20).read()
            sent = True
        except Exception as e:
            print(f"Falha ao enviar ntfy: {type(e).__name__}")
    if not sent:
        print(f"[sem canal de aviso] {title}: {message}")


def load_state():
    try:
        return set(json.loads(STATE_FILE.read_text(encoding="utf-8")))
    except Exception:
        return set()


def save_state(keys):
    STATE_FILE.write_text(json.dumps(sorted(keys)), encoding="utf-8")


def main():
    load_env()
    api = os.environ.get("PISTA_API", "https://pista-de-gelo-api.ae3tecnologia.cloud/api/v1").rstrip("/")
    user, password = os.environ.get("PISTA_USER"), os.environ.get("PISTA_PASS")
    topic = os.environ.get("NTFY_TOPIC", "")
    debug = os.environ.get("PISTA_DEBUG") == "1"
    periods = [p.strip() for p in os.environ.get("PISTA_PERIODS", "1,2").split(",") if p.strip()]
    end = date.fromisoformat(os.environ.get("PISTA_EVENT_END", "2026-12-22"))
    user = (user or "").strip()
    password = (password or "").strip("\r\n")
    if debug:
        print(f"CPF com {sum(c.isdigit() for c in user)} dígitos; senha com {len(password)} caracteres")
    if not user or not password:
        sys.exit("Defina PISTA_USER e PISTA_PASS (veja .env.example).")

    try:
        token = login(api, user, password)
    except Exception as e:
        # Não imprime o corpo da resposta, para não vazar dados pessoais.
        detalhe = type(e).__name__
        if isinstance(e, urllib.error.HTTPError):
            detalhe += f" (HTTP {e.code})"
            try:
                corpo = json.loads(e.read().decode("utf-8", "ignore"))
                msg = corpo.get("message") if isinstance(corpo, dict) else None
                if msg:
                    detalhe += f" mensagem da API: {str(msg)[:200]}"
            except Exception:
                pass
        elif isinstance(e, urllib.error.URLError):
            detalhe += f" ({e.reason})"
        notify(topic, "Monitor da pista: falha no login", f"Não consegui entrar: {detalhe}")
        sys.exit(f"Falha no login: {detalhe}")

    today = datetime.now(TZ).date()
    available = {}  # chave -> descrição
    checked = errors = total_slots = 0
    day = today
    while day <= end:
        for pid in periods:
            url = f"{api}/events/{EVENT_ID}/schedules?date={day.isoformat()}&period_id={pid}"
            try:
                resp = http("GET", url, token=token)
            except urllib.error.HTTPError as e:
                if e.code in (401, 403):
                    token = login(api, user, password)
                    try:
                        resp = http("GET", url, token=token)
                    except Exception:
                        errors += 1
                        continue
                else:
                    # datas ainda não liberadas costumam dar 4xx; ignorar
                    if debug:
                        print(f"{day} turno {pid}: HTTP {e.code}")
                    continue
            except Exception as e:
                errors += 1
                if debug:
                    print(f"{day} turno {pid}: {type(e).__name__}")
                continue
            checked += 1
            for slot in (resp or {}).get("data") or []:
                total_slots += 1
                if slot.get("has_vacancies"):
                    key = f"{slot['id']}|{slot['start_time']}"
                    hora = slot["start_time"][11:16]
                    dd = slot["start_time"][8:10] + "/" + slot["start_time"][5:7]
                    available[key] = f"{dd} {hora} ({PERIOD_NAMES.get(pid, 'turno ' + pid)})"
            time.sleep(0.25)
        day += timedelta(days=1)

    if checked == 0:
        notify(topic, "Monitor da pista: sem leitura", "Nenhuma consulta funcionou. Verifique o script.")
        sys.exit("Nenhuma consulta funcionou.")

    previous = load_state()
    new = {k: v for k, v in available.items() if k not in previous}
    if new:
        lista = "\n".join(sorted(new.values()))
        notify(topic, f"Vaga na pista de gelo! ({len(new)})", lista + "\n\nhttps://pista-de-gelo-agendamento.boavista.rr.gov.br/event/1/scheduling")
    save_state(set(available))
    if new and os.environ.get("FAIL_ON_NEW") == "1":
        print(f"{datetime.now(TZ):%d/%m %H:%M} VAGA NOVA: " + "; ".join(sorted(new.values())))
        sys.exit(3)  # faz o GitHub mandar e-mail de "execução falhou"
    print(f"{datetime.now(TZ):%d/%m %H:%M} consultas={checked} horarios={total_slots} erros={errors} com_vaga={len(available)} novas={len(new)}")


if __name__ == "__main__":
    main()
