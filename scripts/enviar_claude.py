"""Lê o limite do Claude no ai-usagebar e entrega ao relógio.

Só números: {"sessao": %, "reinicio": epoch, "semana": %, "idade": s}. O login do
Claude nunca sai do PC.

Dois jeitos:
- --servir: fica no ar e o relógio busca GET /claude a cada minuto (home lab, IP
  reservado). O relógio pode trocar de IP à vontade.
- envio: POST para o relógio, rodado pelo timer do systemd (precisa saber o IP dele).

Uso: python3 -I scripts/enviar_claude.py --servir [--porta 8765]
     python3 -I scripts/enviar_claude.py [--teste] [--relogio relogio.local]
     --teste mostra o que seria enviado, sem enviar.
"""
import argparse
import json
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

AI_USAGEBAR = Path.home() / ".local/bin/ai-usagebar"
JANELA_SESSAO = 5 * 3600


def le_uso():
    saida = subprocess.run([str(AI_USAGEBAR), "usage", "--json"], capture_output=True,
                           text=True, timeout=60, check=True).stdout
    claude = next((e for e in json.loads(saida)["entries"] if e["id"] == "anthropic"), None)
    if claude is None or claude.get("error") or claude.get("status") != "ready":
        raise RuntimeError(f"ai-usagebar sem dados do Claude: {claude and claude.get('error')}")
    metricas = claude["metrics"]
    sessao = next(m for m in metricas if m.get("window_secs") == JANELA_SESSAO)
    semana = next(m for m in metricas if m["label"].startswith("Weekly"))
    # sem sessão aberta o ai-usagebar manda reset_at nulo; 0 faz o relógio mostrar "renovada"
    reinicio = (datetime.fromisoformat(sessao["reset_at"].replace("Z", "+00:00")).timestamp()
                if sessao.get("reset_at") else 0)
    # idade: há quantos segundos o ai-usagebar leu (pode servir dado de cache)
    lido = datetime.fromisoformat(claude["fetched_at"][:26].rstrip("Z") + "+00:00")
    idade = max(0, int((datetime.now(timezone.utc) - lido).total_seconds()))
    return {"sessao": round(sessao["percent"]), "reinicio": int(reinicio),
            "semana": round(semana["percent"]), "idade": idade}


def servir(porta):
    # lê em segundo plano: o ai-usagebar pode levar segundos e o HTTP do relógio desiste em 5 s
    ultimo = {}  # "dados" e "monotonic" da última leitura boa

    def atualiza():
        while True:
            try:
                ultimo.update(dados=le_uso(), monotonic=time.monotonic())
            except Exception as erro:  # mantém a última leitura; a idade dela só cresce
                print(f"erro: {erro}", file=sys.stderr, flush=True)
            time.sleep(60)

    class Pedido(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path != "/claude" or "dados" not in ultimo:
                self.send_error(404 if self.path != "/claude" else 503)
                return
            dados = dict(ultimo["dados"])
            dados["idade"] += int(time.monotonic() - ultimo["monotonic"])
            corpo = json.dumps(dados).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(corpo)))
            self.end_headers()
            self.wfile.write(corpo)

        def log_message(self, *args):  # um pedido por minuto encheria o journal
            pass

    threading.Thread(target=atualiza, daemon=True).start()
    print(f"servindo /claude na porta {porta}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", porta), Pedido).serve_forever()


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--servir", action="store_true")
    p.add_argument("--porta", type=int, default=8765)
    # nome mDNS: segue o relógio mesmo se o DHCP trocar o IP
    p.add_argument("--relogio", default="relogio.local")
    p.add_argument("--teste", action="store_true")
    args = p.parse_args()
    if args.servir:
        servir(args.porta)
        return
    dados = le_uso()
    if args.teste:
        print(json.dumps(dados))
        return
    req = urllib.request.Request(f"http://{args.relogio}/claude", data=json.dumps(dados).encode(),
                                 headers={"Content-Type": "application/json"})
    # o Wi-Fi do ESP8266 cochila e às vezes perde a primeira tentativa (No route to host)
    for tentativa in range(3):
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                print(r.status, r.read().decode().strip(), json.dumps(dados))
                return
        except urllib.error.URLError:
            if tentativa == 2:
                raise
            time.sleep(5)


if __name__ == "__main__":
    try:
        main()
    except Exception as erro:  # o timer registra no journal; o relógio marca dado velho
        print(f"erro: {erro}", file=sys.stderr)
        sys.exit(1)
