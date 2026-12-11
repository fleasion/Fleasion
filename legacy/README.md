# Legacy Python tools

Nothing here is used anymore. These are Fleasion's former Python format tools,
kept for reference after their logic moved to Rust in libfleasion. They are
not packaged, imported, linted or type-checked, and their dependencies may no
longer be installed.

The folders mirror where each file lived under `src/fleasion/`. The module at
that path now calls libfleasion instead:

| Python file | Now in |
|---|---|
| `cache/tools/ktx_to_png/ktx_to_png.py` | `libfleasion.texture`: `decode_ktx`, `ktx_to_png` |
| `cache/tools/rgba_ktx2.py` | `libfleasion.texture`: `rgba8_mip_chain`, `encode_rgba8_ktx2`, `read_rgba8_ktx2_levels` |
| `cache/tools/orm_compositor.py` | `libfleasion.texture`: `decode_texture_slot`, `orm_mip_chain`, `resize_gray8`, `resize_rgba8` |
| `cache/tools/solidmodel_converter/rbxm/` | `libfleasion.rbx`: `Document.read`, `to_rbxm`, `to_rbxmx` |
| `cache/roblox_document.py` | `libfleasion.rbx`: `classify`, `Document.read` (the RBXMX reader) |
