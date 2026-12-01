from datetime import datetime
from math import isfinite
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AttachmentRef(Contract):
    name: str
    rel_path: str
    mime_type: str = "application/octet-stream"
    sha256: str | None = None


class InboundEnvelope(Contract):
    channel: Literal["cli", "web", "qq", "wecom"]
    chat_key: str
    sender_id: str
    msg_id: str
    reply_to_msg_id: str | None = None
    raw_text: str = ""
    attachments: list[AttachmentRef] = []
    created_at: int


class SummaryCapsule(Contract):
    goal: str = ""
    decisions: list[str] = []
    key_facts: list[str] = []
    open_items: list[str] = []


class TodoDraft(Contract):
    title: str
    raw_time_expr: str = ""
    due_iso: datetime | None = None
    all_day: bool = False
    priority: Literal["normal", "high"] = "normal"
    confidence: float = Field(default=1, ge=0, le=1)


class DocBlock(Contract):
    kind: Literal["heading", "paragraph", "list", "callout"]
    text: str = ""
    level: int = Field(default=1, ge=1, le=6)
    bold: bool = False
    items: list[str] = []


class DocTable(Contract):
    kind: Literal["table"] = "table"
    headers: list[str] = Field(min_length=1)
    rows: list[list[str]]

    @model_validator(mode="after")
    def validate_grid(self):
        if any(len(row) != len(self.headers) for row in self.rows):
            raise ValueError("表格行宽必须与表头一致")
        return self


class DocIR(Contract):
    kind: Literal["doc"] = "doc"
    title: str
    blocks: list[Annotated[DocBlock | DocTable, Field(discriminator="kind")]]
    formats: list[Literal["docx", "pdf", "md", "html"]] = Field(default=["docx"], min_length=1)


class SheetColumn(Contract):
    name: str
    type: Literal["text", "number", "money", "date"] = "text"


class SheetTab(Contract):
    name: str
    columns: list[SheetColumn] = Field(min_length=1)
    rows: list[list[str | int | float | None]]
    sum_columns: list[str] = []

    @model_validator(mode="after")
    def validate_grid(self):
        if any(len(row) != len(self.columns) for row in self.rows):
            raise ValueError("行宽必须与列数一致")
        if set(self.sum_columns) - {c.name for c in self.columns if c.type in ("number", "money")}:
            raise ValueError("汇总列必须是已声明的数值列")
        for row in self.rows:
            for i, col in enumerate(self.columns):
                value = row[i]
                if col.type in ("number", "money") and value not in (None, ""):
                    if isinstance(value, str):
                        row[i] = float(value)
                    if not isfinite(row[i]):
                        raise ValueError("数值列必须是有限数值")
        return self


class SheetIR(Contract):
    kind: Literal["sheet"] = "sheet"
    title: str
    tabs: list[SheetTab] = Field(min_length=1)
    formats: list[Literal["xlsx", "pdf", "md", "html", "docx"]] = Field(default=["xlsx"], min_length=1)


class DeliverableSpec(Contract):
    blueprint: Annotated[DocIR | SheetIR, Field(discriminator="kind")]


class ExtractionResult(Contract):
    intent: Literal["doc", "todo", "qa", "multi_step", "followup"]
    title: str
    inherit_task_id: int | None = None
    reply_text: str = ""
    todos: list[TodoDraft] = []
    deliverable: DeliverableSpec | None = None
    needs_multi_step: bool = False
    gpt_requested: bool = False


class QuickCommandOutcome(Contract):
    handled: bool
    reply_text: str = ""
    changed: bool = False
