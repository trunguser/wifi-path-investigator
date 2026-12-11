import json


MAX_JSON_NESTING = 64


class InvalidJsonValue(ValueError):
    pass


def object_without_duplicate_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise InvalidJsonValue("duplicate object key")
        result[key] = value
    return result


def reject_json_constant(_value):
    raise InvalidJsonValue("non-standard JSON constant")


def validate_json_nesting(value):
    depth = 0
    in_string = False
    escaped = False
    for character in value:
        if in_string:
            if escaped:
                escaped = False
            elif character == "\\":
                escaped = True
            elif character == '"':
                in_string = False
        elif character == '"':
            in_string = True
        elif character in "[{":
            depth += 1
            if depth > MAX_JSON_NESTING:
                raise InvalidJsonValue("JSON nesting exceeds the supported limit")
        elif character in "]}":
            depth -= 1


def strict_json_loads(value):
    if isinstance(value, bytes):
        value = value.decode("utf-8", errors="strict")
    if not isinstance(value, str):
        raise InvalidJsonValue("JSON input must be UTF-8 text")
    validate_json_nesting(value)
    try:
        return json.loads(
            value,
            object_pairs_hook=object_without_duplicate_keys,
            parse_constant=reject_json_constant,
        )
    except RecursionError as error:
        raise InvalidJsonValue("JSON nesting exceeds the supported limit") from error
