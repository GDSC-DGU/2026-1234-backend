from app.programs.guide import service
from app.programs.guide.schemas import GetUsageInput
from app.programs.registry import tool
from app.programs.schemas import ToolOk


@tool(
    name="guide_get_usage",
    description=(
        "아코봇 사용법을 알려 준다. '사용법 알려줘', '처음인데 어떻게 써?', '뭘 물어볼 수 있어?', "
        "'시간표는 어떻게 넣어?'처럼 이 서비스 쓰는 법을 물을 때 쓴다. "
        "기능을 지어내지 말고 이 결과에 있는 내용으로만 답한다."
    ),
)
async def get_usage(args: GetUsageInput) -> ToolOk:
    return service.get_usage(args)
