"""Mede o interpretador com o modelo local real. Uso: python evals/avaliar.py [arquivo.jsonl]"""

from datetime import datetime
import json
from pathlib import Path
import statistics
import sys
import time
from zoneinfo import ZoneInfo

from agenda_bot.config import Settings
from agenda_bot.interpreter import interpret
from agenda_bot.portuguese_time import normalize

sys.stdout.reconfigure(encoding="utf-8")
NOW = datetime(2027, 3, 10, 9, 0, tzinfo=ZoneInfo("America/Sao_Paulo"))  # quarta-feira
source = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).with_name("avaliacao.jsonl")
settings = Settings(ai_provider="ollama")
cases = [json.loads(line) for line in source.read_text(encoding="utf-8").splitlines() if line]
right = dangerous = 0
seconds = []

for case in cases:
    begin = time.perf_counter()
    try:
        result = interpret(case["frase"], settings, now=NOW)
    except Exception as exc:  # falha do modelo conta como erro
        print(f"ERRO   {case['frase']} -> {exc}")
        continue
    finally:
        seconds.append(time.perf_counter() - begin)
    draft, problems = result.draft, []
    if result.kind != case["tipo"]:
        problems.append(f"tipo {result.kind}, esperado {case['tipo']}")
    elif draft:
        got = {"inicio": f"{draft.start:%Y-%m-%dT%H:%M}",
               "duracao": int((draft.end - draft.start).total_seconds() / 60), "lembrete": draft.reminder_minutes}
        want = {"inicio": case["inicio"], "duracao": case.get("duracao", 60), "lembrete": case.get("lembrete")}
        problems += [f"{key} {got[key]}, esperado {want[key]}" for key in want if got[key] != want[key]]
        if normalize(draft.title) not in [normalize(title) for title in case["titulo"]]:
            problems.append(f"título {draft.title!r}")
    # Grave: propor evento quando não devia, ou com início errado.
    severe = bool(draft) and (case["tipo"] != "draft" or f"{draft.start:%Y-%m-%dT%H:%M}" != case["inicio"])
    dangerous += severe
    right += not problems
    if problems:
        print(f"{'GRAVE ' if severe else 'falha '} {case['frase']} -> {'; '.join(problems)} {result.text}")

print(f"\n{source.name} | {settings.ollama_model}")
print(f"Tudo certo: {right}/{len(cases)} ({right / len(cases):.0%})")
print(f"Propostas de evento erradas: {dangerous}/{len(cases)}")
print(f"Tempo por mensagem: mediana {statistics.median(seconds):.1f} s, máximo {max(seconds):.1f} s")
