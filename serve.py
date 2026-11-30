"""PLE verification-first Manage-Execute-Audit (MEA) WebSocket server entrypoint.

Runs inside the serve container (2 CPUs, 4 GB RAM, read-only /opt/harness,
writable 1 GB /tmp and $HOME) and drives the isolated task container over
`taskbridge.Session`.
"""

from __future__ import annotations

import os
import sys
import traceback

import taskbridge

from harness.mea_loop import run_mea_harness


async def solve(session: taskbridge.Session) -> str:
  """Handles one task session with zero-crash defensive guards."""
  try:
    return await run_mea_harness(session)
  except taskbridge.Cancelled:
    return session.final_message or "(stopped: task cancelled)"
  except Exception as exc:
    tb = traceback.format_exc()[-1500:]
    print(f"serve.py caught unhandled error: {type(exc).__name__}: {exc}\n{tb}", file=sys.stderr, flush=True)
    await session.log(f"fatal error recovered cleanly: {type(exc).__name__}: {exc}"[:1500])
    if session.final_message:
      return session.final_message
    raise


if __name__ == "__main__":
  taskbridge.run(solve)
