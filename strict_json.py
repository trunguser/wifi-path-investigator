import json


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


def strict_json_loads(value):
    if isinstance(value, bytes):
        value = value.decode("utf-8", errors="strict")
    if not isinstance(value, str):
        raise InvalidJsonValue("JSON input must be UTF-8 text")
    return json.loads(
        value,
        object_pairs_hook=object_without_duplicate_keys,
        parse_constant=reject_json_constant,
    )
