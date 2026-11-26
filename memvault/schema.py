"""agent_trace_v1 事件校验：所有数据源统一成这一种格式后，才进入 vault 管线。"""

VALID_SCHEMAS = {"codex_trace_v1", "agent_trace_v1"}
REQUIRED_FIELDS = ("event_id", "ts", "agent", "scope", "project", "summary", "status")
VALID_SCOPES = {"infra", "business", "personal"}
LIST_FIELDS = ("details", "decisions", "artifacts", "todo_refs", "next_actions")


def normalize_event(event):
    """只补齐「已知旧格式 completed 事件」隐含的字段，不做其他猜测。"""
    if not isinstance(event, dict):
        return event
    normalized = event.copy()
    if normalized.get("schema_version") == "agent_trace_v1" and normalized.get("type") == "completed":
        if not normalized.get("status"):
            normalized["status"] = "completed"
        if not normalized.get("project"):
            normalized["project"] = "unassigned"
    return normalized


def validate_event(event):
    if not isinstance(event, dict):
        return False, "event_not_object"
    schema_version = event.get("schema_version")
    if not isinstance(schema_version, str) or schema_version not in VALID_SCHEMAS:
        return False, f"unsupported_schema:{event.get('schema_version')}"
    missing = [field for field in REQUIRED_FIELDS
               if not isinstance(event.get(field), str) or not event[field].strip()]
    if missing:
        return False, "missing_fields:" + ",".join(missing)
    if event["scope"] not in VALID_SCOPES:
        return False, f"invalid_scope:{event['scope']}"
    for field in LIST_FIELDS:
        if field in event and event[field] is not None and not isinstance(event[field], list):
            return False, f"invalid_list_field:{field}"
    return True, None


def normalize_and_validate(event):
    normalized = normalize_event(event)
    ok, reason = validate_event(normalized)
    return (normalized if ok else None), reason
