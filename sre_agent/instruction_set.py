"""Load and validate the small, versioned runtime instruction set."""
import json
from pathlib import Path
from typing import Any

INSTRUCTION_SET_PATH = Path(__file__).with_name("instruction_set.json")
REQUIRED_ROLES = {"telemetry", "finops", "remediation"}


def load_instruction_set(path: Path = INSTRUCTION_SET_PATH) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data.get("version"), str) or not data["version"].strip():
        raise ValueError("Instruction set must have a non-empty version.")
    instructions = data.get("instructions")
    if not isinstance(instructions, dict) or set(instructions) != REQUIRED_ROLES:
        raise ValueError(f"Instruction set must define exactly these roles: {sorted(REQUIRED_ROLES)}")
    if any(not isinstance(value, str) or not value.strip() for value in instructions.values()):
        raise ValueError("Every runtime instruction must be a non-empty string.")
    total_chars = sum(len(value) for value in instructions.values())
    budget = data.get("max_total_chars")
    if not isinstance(budget, int) or budget <= 0 or total_chars > budget:
        raise ValueError(f"Instruction budget exceeded: {total_chars} characters; limit is {budget}.")
    return data


def get_instruction(role: str) -> str:
    data = load_instruction_set()
    try:
        return data["instructions"][role]
    except KeyError as exc:
        raise ValueError(f"Unknown instruction role: {role}") from exc
