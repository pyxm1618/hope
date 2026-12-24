from pydantic import BaseModel,field_validator

class DatabaseTextModel(BaseModel):
    @field_validator("*",check_fields=False)
    @classmethod
    def valid_db_text(cls,value):
        if isinstance(value,str) and ("\x00" in value or any(0xD800<=ord(ch)<=0xDFFF for ch in value)):
            raise ValueError("文字包含无法保存的字符，请修改后再提交")
        return value

