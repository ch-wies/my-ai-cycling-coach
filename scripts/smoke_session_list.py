"""Send a short dummy plan through the real session-list call (one billed API call).

Standalone dev tool for verifying that the production request built by
build_sessions_prompt() + request_sessions() is accepted by the real Anthropic
API and returns a parseable session list (story 0019: Sonnet 5.5 rejects a
forced tool_choice, which mocked tests alone could not prove). Uses in-memory
goals and a hardcoded two-week plan; writes no files. Requires a configured
Claude API key and network access. Each run makes one billed call (roughly
$0.01-0.03), so this stays a manual dev tool — not wired into pytest.

Usage:
    python -m scripts.smoke_session_list
"""

import datetime
import logging
import sys

from src.ai.session_list import build_sessions_prompt, request_sessions

_PLAN = """\
# Two-week test plan

## Phase: Base (weeks 1-2)
Goal: aerobic base with one quality session per week.

### Week 1
- Tuesday (indoor): 60 min endurance ride, Zone 2 (60-70% FTP).
- Thursday (indoor): 75 min sweet spot, 3 x 10 min at 88-92% FTP with 5 min easy between, 15 min warm-up ramp.
- Saturday (outdoor): 2 h long endurance ride, Zone 2.

### Week 2
- Tuesday (indoor): 60 min endurance ride with 4 x 30 s cadence spin-ups (100-110 rpm).
- Thursday (indoor): 75 min threshold, 2 x 15 min at 95-100% FTP with 5 min easy between.
- Saturday (outdoor): 2.5 h long endurance ride, Zone 2.
"""


def main() -> int:
    logging.basicConfig(
        level=logging.INFO, format="%(levelname)s %(name)s: %(message)s"
    )
    today = datetime.date.today()
    target = today + datetime.timedelta(days=21)
    goals = {
        "main_goal": "Smoke test",
        "events": [
            {
                "name": "Smoke test target",
                "date": target.isoformat(),
                "priority": "A",
                "description": "",
                "target": True,
            }
        ],
    }
    prompt = build_sessions_prompt(_PLAN, goals, today)
    sessions = request_sessions(prompt, "Smoke session list")

    print(f"\n{len(sessions)} sessions parsed:")
    for session in sessions:
        print(
            f"  {session['date']} W{session['week']} {session['phase']:<6} "
            f"{session['setting']:<7} {session['name']} ({session['duration_min']} min)"
        )
        print(f"      alternative: {session['alternative'] or '(none)'}")
    first = sessions[0]
    print(f"\nFirst session purpose: {first['purpose']}")
    print(f"First session workout:\n{first['workout']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
