"""Structural guarantees about the generated OpenAPI contract (what the frontend and API clients rely on)."""


async def test_no_read_only_operation_takes_a_request_body(client):
    """A bare `list[str]` parameter on a GET is read by FastAPI as a JSON *body*, so `?tags=a&tags=b` is silently
    ignored (this hid a dead tag filter on GET /files). Query lists must be declared with Query()."""
    spec = (await client.get("/openapi.json")).json()

    offenders = sorted(f"{method.upper()} {path}" for path, ops in spec["paths"].items()
                       for method, op in ops.items()
                       if method in ("get", "head", "delete") and "requestBody" in op)

    assert offenders == []


async def test_files_list_declares_tags_as_a_repeatable_query_parameter(client):
    spec = (await client.get("/openapi.json")).json()

    params = {p["name"]: p for p in spec["paths"]["/api/v1/files"]["get"]["parameters"]}

    assert params["tags"]["in"] == "query"
    assert "array" in str(params["tags"]["schema"])  # ?tags=a&tags=b


async def test_id_fields_and_path_params_carry_their_id_kind(client):
    """`app/ids.py` NewTypes surface as `x-id-kind` (type stays integer) so the frontend codegen can brand them (Y5)."""
    spec = (await client.get("/openapi.json")).json()
    schemas = spec["components"]["schemas"]

    assert schemas["PrinterOut"]["properties"]["id"]["x-id-kind"] == "printer"
    assert schemas["PrinterOut"]["properties"]["id"]["type"] == "integer"
    assert schemas["JobOut"]["properties"]["id"]["x-id-kind"] == "job"
    assert schemas["JobOut"]["properties"]["uploaded_file_id"]["x-id-kind"] == "file"
    assert schemas["ProjectOut"]["properties"]["id"]["x-id-kind"] == "project"
    assert schemas["ProjectOut"]["properties"]["customer_id"]["anyOf"][0]["x-id-kind"] == "customer"
    assert schemas["OrderOut"]["properties"]["id"]["x-id-kind"] == "order"
    params = spec["paths"]["/api/v1/printers/{printer_id}/pause"]["post"]["parameters"]
    printer_param = next(p for p in params if p["name"] == "printer_id")
    assert printer_param["schema"] == {"type": "integer", "title": "Printer Id", "x-id-kind": "printer"}


async def test_remaining_id_kinds_are_tagged_on_fields_and_path_params(client):
    """Group, project item, sliced version, payment and tag ids carry their kind too (BIZ-410), on fields and path params."""
    spec = (await client.get("/openapi.json")).json()
    schemas = spec["components"]["schemas"]

    assert schemas["GroupOut"]["properties"]["id"]["x-id-kind"] == "group"
    assert schemas["ProjectItemOut"]["properties"]["id"]["x-id-kind"] == "project-item"
    assert schemas["ProjectItemOut"]["properties"]["group_id"]["anyOf"][0]["x-id-kind"] == "group"
    assert schemas["JobOut"]["properties"]["sliced_version_id"]["anyOf"][0]["x-id-kind"] == "sliced-version"
    assert schemas["PaymentOut"]["properties"]["id"]["x-id-kind"] == "payment"
    assert schemas["TagOut"]["properties"]["id"]["x-id-kind"] == "tag"
    assert schemas["PlatePart"]["properties"]["project_item_id"]["x-id-kind"] == "project-item"
    for path, method, name, kind in (
        ("/api/v1/projects/{project_id}/groups/{group_id}", "delete", "group_id", "group"),
        ("/api/v1/projects/{project_id}/items/{item_id}", "delete", "item_id", "project-item"),
        ("/api/v1/projects/{project_id}/payments/{payment_id}", "delete", "payment_id", "payment"),
        ("/api/v1/tags/{tag_id}", "delete", "tag_id", "tag"),
    ):
        param = next(p for p in spec["paths"][path][method]["parameters"] if p["name"] == name)
        assert param["schema"]["x-id-kind"] == kind, (path, name)
