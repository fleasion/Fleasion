# Legacy Python tools

Nothing here is used anymore. These are Fleasion's former Python format tools,
kept for reference after their logic moved to Rust in libfleasion. They are
not packaged, imported, linted or type-checked, and their dependencies may no
longer be installed.

The folders mirror where each file lived under `src/fleasion/`. Where a module
still exists at that path it calls libfleasion; otherwise its callers use
libfleasion directly:

| Python file | Now in |
|---|---|
| `cache/tools/ktx_to_png/ktx_to_png.py` | `libfleasion.texture`: `decode_ktx`, `ktx_to_png`, which load libktx themselves |
| `cache/tools/rgba_ktx2.py` | `libfleasion.texture`: `RgbaImage.to_ktx2`, `RgbaImage.mip_chain`, `MipChain.to_ktx2`, `MipChain.read` |
| `cache/tools/orm_compositor.py` | `libfleasion.texture`: `composite_orm`, `decode_image`, `RgbaImage.orm_mip_chain` |
| `cache/tools/solidmodel_converter/rbxm/` | `libfleasion.rbx`: `Document.read`, `to_rbxm`, `to_rbxmx` |
| `cache/roblox_document.py` | `libfleasion.asset.classify`, which tells places from models, and `libfleasion.rbx.convert` |
| `cache/mesh_processing.py` | `libfleasion.mesh`: `is_mesh`, `to_obj`, `Mesh` |
| `cache/mesh_rig.py` | `libfleasion.mesh`: `is_rigged`, `RiggedMesh`, `export_glb` |
| `cache/tools/solidmodel_converter/obj_to_mesh.py` | `libfleasion.mesh` for OBJ import and FileMesh v2 output |
| `cache/tools/solidmodel_converter/csg_mesh.py` | `libfleasion.csg` for CSGMDL v2–v5 and OBJ export |
| `cache/tools/solidmodel_converter/obj_to_csg.py` | `libfleasion.csg` for OBJ import and tangent generation |
| `cache/rbxm_parser.py` | `libfleasion.animation`: `keyframes`, read through `libfleasion.rbx` |
| `utils/animation/converter.py` | `libfleasion.animation`: `detect_rig`, `keyframes`, `to_keyframes` |
| `utils/animation/r15_to_r6.py` | `libfleasion.animation`: `convert_rig`, `to_curves` |
| `utils/animation/rig_data.py` | The reference rigs inside `libfleasion.animation` |
