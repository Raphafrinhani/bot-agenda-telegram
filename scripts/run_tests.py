"""Execute testes em uma pasta temporária exclusiva, sem cache compartilhado."""

from pathlib import Path
import subprocess
import sys
import tempfile


def main() -> int:
    project_root = Path(__file__).resolve().parents[1]
    # A pasta pertence a esta execução. O basetemp ainda não existe, evitando
    # que o pytest limpe qualquer pasta preexistente do usuário.
    run_root = Path(tempfile.mkdtemp(prefix="agenda-bot-tests-"))
    print(f"Arquivos temporários desta execução: {run_root}", flush=True)
    return subprocess.call(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
         "--basetemp", str(run_root / "pytest")],
        cwd=project_root,
    )


if __name__ == "__main__":
    raise SystemExit(main())
