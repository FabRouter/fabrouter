# Autodesk Fusion MCP -> FabRouter (short note)

Autodesk documents a local Fusion MCP server (Preferences > General > API > "Fusion MCP Server
(runs locally on this device)", `http://127.0.0.1:27182/mcp`, MCP over Streamable HTTP, no
sign-in): see
[Connecting to the Autodesk Fusion MCP Server](https://help.autodesk.com/cloudhelp/ENU/ADSKMCP-FusionDesktopMcp/files/ADSKMCP_FusionDesktopMcp_connecting_to_the_fusion_mcp_server_html.html)
and the [Fusion MCPs overview](https://help.autodesk.com/cloudhelp/ENU/Fusion-MCP/files/FMCP-OVERVIEW.htm).

Neither page lists the server's tool names or documents a STEP/STL export tool -- both say the
client discovers the tool set at connection time, and the set can change between Fusion releases.
Autodesk's separate **cloud** server (Fusion Compute MCP, a different product) does document an
export-to-STEP/STL tool, but that is not the local desktop server this page is about, and its
output is a browser-viewable link rather than a local file FabRouter can read with `step_path`.

Until Autodesk's local server documents an export tool, there is no verified way to get a STEP or
mesh out of it for a FabRouter handoff without the person doing it by hand (Fusion's own
File -> Export). If your agent's tool list shows an export tool once connected, treat it the same
way as the FreeCAD recipe ([freecad.md](freecad.md)): export STEP for `cnc_milling`/`cnc_turning`/
`laser_cut_bend`/`injection_moulding`, or STL/3MF for `fdm`/`sls_mjf`, then hand the file to
`check_part`/`estimate_cost`/`compare_processes` the same way. Do not assume a tool name until you
have seen it in that session's own tool list -- do not invent one from this note.
