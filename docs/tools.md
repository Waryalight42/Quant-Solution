# Local research tools

Use the SDK from a trusted local application. The [REST dispatcher](../src/quant_solution/integrations/api.py)
and [MCP stdio server](../src/quant_solution/integrations/mcp.py) share the same operations.
They never open an HTTP listener, read provider keys, call a model or
install project tables. Python 3.12+ and the core package suffice.

## Try a calculation

```python
from quant_solution.integrations import Tools

tools = Tools()
methods = tools.call("methods", {})["methods"]
answer = tools.call("compute", {
    "method": "npv",
    "values": {"cashflows": [0, 110], "rate": 0.1},
})
assert answer["value"] == 100.0
print(answer["unit"], answer["calculations"], answer["assumptions"])
```

`methods` describes names, units and input shapes. `compute` accepts an
exact built-in method key and numeric inputs. The [registry](methods.md)
checks domains and compares two implementations. A failed cross-check
returns an error. Agreement cannot establish that a model fits a real situation.

## Limit access

Supply a trusted, existing `Project`. Initialize the [notebook](review.md)
and [queue](acquisition.md) separately when needed. Each client's explicit
allowlist replaces the default pair of arithmetic tools. An empty list
disables everything. Requests cannot select a project, grant permissions,
modify claims, run jobs, load plugins or choose new implementations.

```python
from quant_solution.integrations import Tools
from quant_solution.project import Project

project = Project("workspace")
reader = Tools(project, allow=frozenset({"search", "suggest"}))
result = reader.call("search", {"query": "present value", "limit": 3})
for hit in result["hits"]:
    print(hit["subject"], hit["token"], hit["statement"])
```

| Tool | Local SDK and in-process UI | MCP and `call_for_model` |
| --- | --- | --- |
| `methods`, `compute` | Built-in code only, no project required | Same |
| `search` | Accepted claims with `INDEX` and `EXPORT` on required evidence | Also `INFER`. Returns only subject keys and revision tokens |
| `suggest` | Same evidence rights as model-facing search and the exact current accepted token | Same |
| `job_status` | Explicitly listed job ID, `EXPORT` on `job:<id>` and active acquisition grants | Also `INFER` on `job:<id>` |

The owner records grants separately. A review decision never supplies
permission. Storage and extraction must remain authorized for source and
component receipts, including current and historical prerequisite evidence.
Search applies disclosure and inference filters **before** ranking.
Inaccessible rows cannot contribute to term statistics. Missing grants can
yield empty search results. See the [search limits](retrieval.md) for
literal term handling. Tools return up to 10 hits, with a default of 5.

Search and suggestions check validity before and after work. Permission or
notebook changes can abort a call even when a grant was restored. Refresh and
review the selection before retrying. Later withdrawal cannot recall
results already given to a client.

For job state, use `Tools(project, allow=frozenset({"job_status"}), jobs=frozenset({job_id}))`
and call `job_status` with `{"job": job_id}`. The origin needs current
`DISCOVER`, `METADATA` and `STORE` on `replay:<provider>` or
`provider:<provider>`. Two transactions compare grants and saved state.
Results contain only state, page count, received count and retry counter.
Budget-derived readiness, queries, cursors, provider records and audit
details stay local.

## Preview an offline suggestion

Pass `{"subject": hit["subject"], "token": hit["token"]}` to `suggest`.
The local method matcher reads up to 1,024 characters of an accepted
statement. Up to three built-in keys enter the message adapter. A first-place
tie or empty match causes abstention. The deterministic mock chooses the
first remaining key. Misleading text can still affect ranking. A suggestion
requires human review and cannot execute a method or grant authority.

```python
from quant_solution.integrations import ChatAdapter

adapter = ChatAdapter(("npv", "bond_price"))
message = adapter.request()
assert message["response_format"]["json_schema"]["strict"]
assert adapter.mock() == "npv"
```

The [Chat Completions structured-output format](https://developers.openai.com/api/docs/guides/structured-outputs?api-mode=chat)
uses an offline model placeholder here. Only built-in method names enter
the example user message. Source text, claim prose, identifiers, user
instructions and financial data stay out. `parse(response_bytes)` accepts
one completed assistant choice containing just a listed method or
`abstain`. It rejects refusals, tool calls, extra message or content fields
and invalid JSON. It discards response metadata. Neither a live provider
nor model quality was tested.

## Local routes and stdio

```python
from quant_solution.integrations import Tools
from quant_solution.integrations.api import dispatch

tools = Tools()
status, listing = dispatch(tools, "GET", "/v1/tools")
status, result = dispatch(tools, "POST", "/v1/tools/compute",
    b'{"method":"npv","values":{"cashflows":[0,110],"rate":0.1}}')
assert (status, result["value"]) == (200, 100.0)
```

The dispatcher recognizes `GET /v1/tools` and `POST /v1/tools/{enabled_name}`
and returns a status and dictionary. Keep this inside a trusted UI. Render
reviewed statements as untrusted plain text. These routes provide no
authentication, TLS, public server or model boundary.

Start an arithmetic-only MCP server with this command.

```sh
python -m quant_solution.integrations.mcp
```

To expose only model-authorized search, use
`python -m quant_solution.integrations.mcp --project workspace --allow search`.
Repeat `--allow` per tool and `--job` per permitted job. Use a trusted
client and review its logging and forwarding. Subject identifiers,
membership, counts and numerical results can be sensitive. An inference
grant does not confer redistribution rights. The tools cannot sandbox
a client with independent access to project files.

The serial server implements the [MCP initialization sequence](https://modelcontextprotocol.io/specification/2025-11-25/basic/lifecycle),
`ping`, [tool listing and calls](https://modelcontextprotocol.io/specification/2025-11-25/server/tools)
over [newline-framed UTF-8 stdio](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports).
It negotiates 2025-11-25 or 2025-06-18 and returns both structured objects
and equivalent JSON text. The upstream client exercised 2025-11-25.
Notifications never run tools. Duplicate request IDs, invalid arguments
and unsupported methods fail. There is no sampling, task scheduling,
resource listing or HTTP transport.

Inputs allow up to 65,536 UTF-8 bytes, 12 levels below the root, 2,048
values, 64 members per object and 256 items per array. JSON fields must be
unique. JSON floating-point tokens must fit 128 characters and round-trip
through Python's shortest float representation without changing the decimal
value. For example, `0.1` and `1.00e-1` are accepted. Both `1e-324` and
`1000000000000.00001` are rejected. Nonfinite and nonzero subnormal floats
are refused in the SDK too. Use raw JSON at the input boundary. The SDK
cannot detect precision lost by another parser before the call. Computations
still use floating-point arithmetic.

Sessions end on EOF, an oversized frame or 4,096 input frames. Malformed
frames, repeated IDs and notifications count. Only the first valid
`notifications/initialized` transition has a separate allowance of one.

## Reproduce the controls

```sh
python -B -m unittest discover -s tests -p test_tools.py
python -B -m unittest discover -s tests -p test_protocols.py
```

Tests create synthetic workspaces and check all registered examples,
permission changes, invalid messages, read-only operation and real
subprocess exchanges. The optional interoperability test skips when
its exact client package is absent.

For that test only, install [mcp 1.30.0](https://pypi.org/project/mcp/1.30.0/)
in a separate environment. Run the same commands with the checkout's
`src` on `PYTHONPATH`. Installation may require internet access. Runtime
uses local pipes. The [official Python SDK](https://github.com/modelcontextprotocol/python-sdk)
is MIT-licensed. The tested wheel included its MIT license and had SHA-256
`666edb5009503e1047c9d60346a756f94b261f05cc2625f23d41c728ffc484d0`.
On Windows CPython 3.13.1 the isolated client used 30 binary distributions
totaling 15,654,866 bytes of wheels. The project does not bundle the client
or lock its transitive packages. Tests exercised the server with site
packages disabled. No production integration was tested.
