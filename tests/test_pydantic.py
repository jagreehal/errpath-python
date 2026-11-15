"""Result inside Pydantic models: validation, JSON both ways, JSON Schema."""

import subprocess
import sys

import pytest

from errpath import Err, Ok, Result

pydantic = pytest.importorskip("pydantic")
from pydantic import BaseModel, TypeAdapter, ValidationError  # noqa: E402


class User(BaseModel):
    name: str


class Response(BaseModel):
    result: Result[User, str]


def test_validates_both_payloads() -> None:
    assert Response(result=Ok(User(name="Ada"))).result == Ok(User(name="Ada"))
    assert Response(result=Err("not found")).result == Err("not found")
    with pytest.raises(ValidationError):
        Response(result=Ok("not a User"))  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        Response(result=Err(42))  # type: ignore[arg-type]


def test_json_round_trip() -> None:
    for result in (Ok(User(name="Ada")), Err("not found")):
        response = Response(result=result)
        assert Response.model_validate_json(response.model_dump_json()) == response

    assert Response(result=Ok(User(name="Ada"))).model_dump() == {
        "result": {"ok": True, "value": {"name": "Ada"}}
    }
    assert (
        Response(result=Err("nope")).model_dump_json() == '{"result":{"ok":false,"error":"nope"}}'
    )


def test_reads_plain_json() -> None:
    ok_json = '{"result": {"ok": true, "value": {"name": "Ada"}}}'
    assert Response.model_validate_json(ok_json).result == Ok(User(name="Ada"))
    assert Response.model_validate_json('{"result": {"ok": false, "error": "x"}}').result == Err(
        "x"
    )
    with pytest.raises(ValidationError):
        Response.model_validate_json('{"result": {"ok": true, "value": 5}}')


def test_exception_errors_serialize_one_way() -> None:
    adapter = TypeAdapter(Result[int, ValueError | KeyError])
    assert adapter.dump_python(Err(KeyError("sku"))) == {
        "ok": False,
        "error": {"type": "KeyError", "message": "'sku'"},
    }
    assert adapter.validate_python(Err(ValueError("x"))).error.args == ("x",)
    with pytest.raises(ValidationError):
        adapter.validate_python(Err(OSError("not one of the declared types")))
    with pytest.raises(ValidationError):  # an exception can't be rebuilt from JSON
        adapter.validate_json('{"ok": false, "error": {"type": "KeyError", "message": "x"}}')


def test_json_schema_describes_both_shapes() -> None:
    schema = Response.model_json_schema()
    shapes = schema["properties"]["result"]["anyOf"]
    assert [s["properties"]["ok"]["const"] for s in shapes] == [True, False]
    assert shapes[0]["properties"]["value"] == {"$ref": "#/$defs/User"}
    assert shapes[1]["properties"]["error"]["type"] == "string"


def test_importing_errpath_does_not_load_pydantic_support() -> None:
    code = (
        "import sys, errpath; print('errpath._pydantic' in sys.modules, 'pydantic' in sys.modules)"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.split() == ["False", "False"]


def test_include_and_exclude_reach_the_payload() -> None:
    """Excluding a nested field must not leak it through the Result."""

    class Account(BaseModel):
        name: str
        secret: str

    class Reply(BaseModel):
        result: Result[Account, str]

    reply = Reply(result=Ok(Account(name="Ada", secret="s3cret")))
    hide = {"result": {"value": {"secret"}}}
    assert reply.model_dump(exclude=hide) == {"result": {"ok": True, "value": {"name": "Ada"}}}
    assert "s3cret" not in reply.model_dump_json(exclude=hide)
    assert reply.model_dump(include={"result": {"ok": True, "value": {"name"}}}) == {
        "result": {"ok": True, "value": {"name": "Ada"}}
    }


def test_serialization_schema_matches_what_is_written() -> None:
    """The documented shape of an exception error must be the {type, message} we write."""
    schema = TypeAdapter(Result[int, ValueError]).json_schema(mode="serialization")
    error = schema["anyOf"][1]["properties"]["error"]
    assert error["type"] == "object"
    assert error["required"] == ["type", "message"]
    assert schema["anyOf"][0]["properties"]["value"]["type"] == "integer"


def test_serialization_schema_for_model_payloads() -> None:
    schema = Response.model_json_schema(mode="serialization")
    shapes = schema["properties"]["result"]["anyOf"]
    assert shapes[0]["properties"]["value"] == {"$ref": "#/$defs/User"}
    assert shapes[1]["properties"]["error"]["type"] == "string"


def test_exclude_on_exception_error() -> None:
    adapter = TypeAdapter(Result[User, ValueError])
    assert adapter.dump_python(Err(ValueError("bad")), exclude={"error": {"message"}}) == {
        "ok": False,
        "error": {"type": "ValueError"},
    }
    assert (
        adapter.dump_json(Ok(User(name="Ada")), exclude={"value": {"name"}})
        == b'{"ok":true,"value":{}}'
    )
