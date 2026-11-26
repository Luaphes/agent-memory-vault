"""agent_trace_v1 事件校验：所有数据源统一成这一种格式后，才进入 vault 管线。"""

VALID_SCHEMAS = {"codex_trace_v1", "agent_trace_v1"}
REQUIRED_FIELDS = ("event_id", "ts", "agent", "scope", "project", "summary", "status")
VALID_SCOPES = {"infra", "business", "personal"}
LIST_FIELDS = ("details", "facts", "decisions", "knowledge", "artifacts", "todo_refs", "next_actions")

# agent 写 trace 时固定的四类内容（夜间提取的强提示）：
#   facts      事实：用户偏好、环境配置、项目现状等「是什么」
#   decisions  决策：结构化对象 {topic, decision, alternatives, rationale}
#   knowledge  知识：根因、踩坑、为什么（why）；可复用的 how 应该写成 skill，而不是 trace
#   next_actions 待办：会被 validate 自动转成 inbox 提案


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


def validate_for_write(event):
    """写入时的严格校验（只用于 memvault log）：在通用校验之上，decisions 必须是结构化对象，
    facts / knowledge / next_actions 必须是非空字符串。管道读取历史日志时不做这层检查，以兼容旧数据。"""
    normalized, reason = normalize_and_validate(event)
    if normalized is None:
        return None, reason
    for d in normalized.get("decisions") or []:
        if not isinstance(d, dict):
            return None, "decisions_must_be_objects:{topic,decision,alternatives,rationale}"
        if not all(isinstance(d.get(k), str) and d[k].strip() for k in ("topic", "decision")):
            return None, "decision_requires_topic_and_decision"
    for field in ("facts", "knowledge", "next_actions"):
        if any(not isinstance(x, str) or not x.strip() for x in normalized.get(field) or []):
            return None, f"{field}_must_be_non_empty_strings"
    return normalized, None
