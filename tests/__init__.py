from app.core.config import Settings

# 테스트는 개발자의 .env를 읽지 않는다. 실제 LLM 키나 DB 주소가 테스트에 쓰이는 것을 막는다.
# conftest.py가 app을 import할 때 이미 설정을 읽으므로, 그보다 먼저 실행되는 여기에 둔다.
Settings.model_config["env_file"] = None
