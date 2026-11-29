"""The eval's test conversations, read from eval/scenarios/*.json."""

from pathlib import Path
from typing import Literal

from pydantic import BaseModel


SCENARIO_DIR = Path(__file__).resolve().parent / "scenarios"

Split = Literal["tuning", "reporting"]

class ScenarioTurn(BaseModel):
    role: Literal["user","assistant"]
    content:str
    anchored_text:str | None = None
    occurrence: int =1


class ScenarioBranch(BaseModel):
    from_turn:int
    anchored_text:str
    occurrence:int = 1
    question: str


class JudgeNotes(BaseModel):
    must: list[str]
    must_not: list[str]
    reference:str

class Scenario(BaseModel):
    id:str
    split:Split
    tests:str
    turns:list[ScenarioTurn]
    branch: ScenarioBranch
    judge: JudgeNotes


def load_scenarios(split:Split | None = None, directory: Path=SCENARIO_DIR):
    """Every scenario, in file-name order, or only one split's."""

    scenarios = [
        Scenario.model_validate_json(path.read_text(encoding='utf-8'))
        for path in sorted(directory.glob("*.json"))
    ]

    if split is not None:
        scenarios = [scenario for scenario in scenarios if scenario.split==split]


    return scenarios


