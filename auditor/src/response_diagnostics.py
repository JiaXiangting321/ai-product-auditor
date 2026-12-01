"""Bounded diagnostics for malformed model responses. Do not log request data."""
import json
import re

SECRET_FIELD=re.compile(
    r'("(?:authorization|api[_-]?key|openai_api_key|access[_-]?token|secret)"\s*:\s*)"(?:[^"\\]|\\.)*"',
    re.IGNORECASE,
)
KEY_TOKEN=re.compile(r"(?<![a-z0-9])(?:sk-[a-z0-9_-]{12,}|bearer\s+[a-z0-9._~+/=-]{8,})",re.IGNORECASE)
MAX_RETAINED=256*1024


class ResponseFieldError(ValueError):
    def __init__(self,path,code):
        self.path,self.code=path,code
        super().__init__(f"{path}: {code}")


def sanitize(answer, secret):
    if secret:
        answer=answer.replace(secret,"[redacted]")
    answer=SECRET_FIELD.sub(r'\1"[redacted]"',answer)
    answer=KEY_TOKEN.sub("[redacted]",answer)
    encoded=answer.encode("utf-8")
    return encoded[:MAX_RETAINED].decode("utf-8",errors="ignore"),len(encoded)>MAX_RETAINED
