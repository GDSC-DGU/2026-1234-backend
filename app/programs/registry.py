import importlib
import inspect
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, TypeVar, get_type_hints

from pydantic import BaseModel

from app.programs.schemas import ToolContext, ToolResult

# 프로그램의 tools.py를 여기에 한 줄씩 추가한다.
PROGRAM_MODULES: list[str] = [
    "app.programs.cafeteria.tools",
    "app.programs.notice.tools",
    "app.programs.navigation.tools",
    "app.timetable.tools",
    "app.programs.guide.tools",
]

# <프로그램>_<기능>. OpenAI·Claude tool 이름 규칙(영문·숫자·_·-, 64자 이하) 안에 들어간다.
TOOL_NAME_PATTERN = re.compile(r"^[a-z][a-z0-9]*(_[a-z0-9]+)+$")
TOOL_NAME_MAX_LENGTH = 64

# (args) 또는 (args, ctx: ToolContext)를 받는 async 함수
ToolFunc = Callable[..., Awaitable[ToolResult]]
F = TypeVar("F", bound=ToolFunc)


@dataclass(frozen=True)
class RegisteredTool:
    name: str
    description: str
    input_model: type[BaseModel]
    func: ToolFunc
    timeout: float | None
    wants_context: bool = False  # 두 번째 인자로 ToolContext를 받는지
    requires_user: bool = False  # 로그인한 사용자가 없으면 항상 실패하는지
    requires_location: bool = False  # 현재 위치가 없으면 쓸모가 없는지

    def input_schema(self) -> dict[str, Any]:
        return self.input_model.model_json_schema()


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, RegisteredTool] = {}

    def register(
        self,
        name: str,
        description: str,
        func: ToolFunc,
        timeout: float | None = None,
        *,
        requires_user: bool = False,
        requires_location: bool = False,
    ) -> RegisteredTool:
        if len(name) > TOOL_NAME_MAX_LENGTH or not TOOL_NAME_PATTERN.fullmatch(name):
            raise ValueError(f"tool 이름은 '<프로그램>_<기능>' 형식이어야 합니다: {name}")
        if name in self._tools:
            raise ValueError(f"이미 등록된 tool 이름입니다: {name}")
        if not inspect.iscoroutinefunction(func):
            raise TypeError(f"tool 함수는 async def여야 합니다: {name}")
        input_model, wants_context = _inspect_params(name, func)
        registered = RegisteredTool(
            name=name,
            description=description,
            input_model=input_model,
            func=func,
            timeout=timeout,
            wants_context=wants_context,
            requires_user=requires_user,
            requires_location=requires_location,
        )
        self._tools[name] = registered
        return registered

    def tool(
        self,
        name: str,
        description: str,
        timeout: float | None = None,
        *,
        requires_user: bool = False,
        requires_location: bool = False,
    ) -> Callable[[F], F]:
        def decorator(func: F) -> F:
            self.register(
                name,
                description,
                func,
                timeout,
                requires_user=requires_user,
                requires_location=requires_location,
            )
            return func

        return decorator

    def get(self, name: str) -> RegisteredTool | None:
        return self._tools.get(name)

    def all(self) -> list[RegisteredTool]:
        return list(self._tools.values())


def _inspect_params(name: str, func: ToolFunc) -> tuple[type[BaseModel], bool]:
    """(입력 모델, ToolContext를 받는지). 인자는 (args) 또는 (args, ctx: ToolContext)만 된다."""
    params = list(inspect.signature(func).parameters)
    if len(params) not in (1, 2):
        raise TypeError(f"tool 함수는 (args) 또는 (args, ctx)만 받아야 합니다: {name}")
    hints = get_type_hints(func)
    model = hints.get(params[0])
    if not (inspect.isclass(model) and issubclass(model, BaseModel)):
        raise TypeError(f"tool 함수의 인자에는 Pydantic 모델 타입 힌트가 필요합니다: {name}")
    if len(params) == 2 and hints.get(params[1]) is not ToolContext:
        raise TypeError(f"tool 함수의 두 번째 인자는 ToolContext여야 합니다: {name}")
    return model, len(params) == 2


default_registry = ToolRegistry()
tool = default_registry.tool


def load_programs(modules: list[str] | None = None) -> None:
    """프로그램 모듈을 import해서 @tool 등록을 일으킨다. 앱 시작 때 한 번 부른다."""
    for module in PROGRAM_MODULES if modules is None else modules:
        importlib.import_module(module)
