"""DepScout's assessment agent (DS-61; PLAN.md, "Assessment pipeline"; ADR-0005, ADR-0006).

One run: a request in (a release, and optionally a question), a report out. ``assess_package``
always runs first and sets the floor; the model may add checks within its profile, then writes
the report, which the output guard holds to the floor and to this run's evidence.

- ``tools``: ``ToolRunner``, and ``McpToolRunner`` (DepScout's MCP server, as the user).
- ``graph``: the LangGraph pipeline.
- ``report``: what the model writes, and the final report.
- ``cli``: ``depscout-agent``, a request in, a JSON report out.
"""
