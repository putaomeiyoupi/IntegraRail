"""MCP 调试域字段白名单（PLAN WP7 · 独立模块，由 `fields.py` 末尾合并进唯一 `FIELDS`）。

`build_fields(username)` 返回「表名 → {输出字段: 源列字符串 / 解析函数}」字典。
`_ref_attr` / `_material_attr` / `Resolver` 复用 `fields_warehouse.py` 的同一实现
（与 `fields.py` 的 `_username` / `_material_attr` 同口径，不另立第二套）。
按域分组小函数构建（避免单函数 >100 行 C15 门禁）。

规则同 `fields.py`：字符串项必须是该表模型列（守卫逐表断言）；派生字段走解析函数。
"""
from __future__ import annotations

from typing import Any, Callable

from .fields_warehouse import Resolver, _material_attr, _ref_attr


def _stage_name(obj: Any, lk: dict) -> Any:
    """``record.stage_id`` → `lookups["stages"][id].name`（记录列表的 stage_name 回填）。"""
    sid = getattr(obj, "stage_id", None)
    if sid is None:
        return None
    s = lk.get("stages", {}).get(sid)
    return getattr(s, "name", None) if s is not None else None


def _project_fields(username: Callable[[str], Resolver]) -> dict[str, dict[str, Any]]:
    """项目树节点 / 系统分类树 / 位置树 / 模板 / 模板适用物料。"""
    return {
        "project_nodes": {
            "id": "id",
            "parent_id": "parent_id",
            "code": "code",
            "name": "name",
            "node_type": "node_type",
            "sort_order": "sort_order",
            "is_active": "is_active",
            "remark": "remark",
            "created_at": "created_at",
        },
        "commissioning_categories": {
            "id": "id",
            "project_id": "project_id",
            "parent_id": "parent_id",
            "name": "name",
            "sort_order": "sort_order",
            "is_active": "is_active",
            "remark": "remark",
            "created_at": "created_at",
        },
        "commissioning_locations": {
            "id": "id",
            "project_id": "project_id",
            "parent_id": "parent_id",
            "name": "name",
            "code": "code",
            "node_type": "node_type",
            "sort_order": "sort_order",
            "is_active": "is_active",
            "remark": "remark",
            "created_at": "created_at",
        },
        "commissioning_templates": {
            "id": "id",
            "category_id": "category_id",
            "category_name": _ref_attr("commissioning_categories", "category_id", "name"),
            "name": "name",
            "description": "description",
            "default_install_location": "default_install_location",
            "is_shared": "is_shared",
            "is_active": "is_active",
            "remark": "remark",
            "created_at": "created_at",
            "updated_at": "updated_at",
        },
        "commissioning_template_materials": {
            "id": "id",
            "template_id": "template_id",
            "material_id": "material_id",
            "material_code": _material_attr("code"),
            "material_name": _material_attr("name"),
            "spec": _material_attr("spec"),
            "unit": _material_attr("unit"),
            "created_at": "created_at",
        },
    }


def _device_fields(username: Callable[[str], Resolver]) -> dict[str, dict[str, Any]]:
    """设备台账 / 阶段 / 设备阶段结论 / 设备装配段。"""
    return {
        "devices": {
            "id": "id",
            "project_node_id": "project_node_id",
            "project_node_name": _ref_attr("project_nodes", "project_node_id", "name"),
            "category_id": "category_id",
            "category_name": _ref_attr("categories", "category_id", "name"),
            "template_id": "template_id",
            "template_name": _ref_attr("templates", "template_id", "name"),
            "location_id": "location_id",
            "code": "code",
            "name": "name",
            "model": "model",
            "serial_no": "serial_no",
            "install_location": "install_location",
            "status": "status",
            "is_frozen": "is_frozen",
            "frozen_node": "frozen_node",
            "frozen_at": "frozen_at",
            "is_active": "is_active",
            "is_void": "is_void",
            "void_reason": "void_reason",
            "voided_at": "voided_at",
            "asset_external": "asset_external",
            "remark": "remark",
            "created_by_name": username("created_by"),
            "created_at": "created_at",
            "updated_at": "updated_at",
        },
        "commissioning_stages": {
            "id": "id",
            "project_id": "project_id",
            "name": "name",
            "code": "code",
            "sort_order": "sort_order",
            "is_active": "is_active",
            "sort_prev": "sort_prev",
            "depend_mode": "depend_mode",
            "remark": "remark",
            "created_at": "created_at",
            "updated_at": "updated_at",
        },
        "commissioning_device_stage_states": {
            "id": "id",
            "device_id": "device_id",
            "stage_id": "stage_id",
            "status": "status",
            "reopen_from": "reopen_from",
            "remark": "remark",
            "created_at": "created_at",
            "updated_at": "updated_at",
        },
        "commissioning_device_assets": {
            "id": "id",
            "device_id": "device_id",
            "asset_id": "asset_id",
            "asset_code": _ref_attr("assets", "asset_id", "asset_code"),
            "seq": "seq",
            "installed_at": "installed_at",
            "installed_by_name": username("installed_by"),
            "removed_at": "removed_at",
            "removed_by_name": username("removed_by"),
            "remove_reason": "remove_reason",
            "note": "note",
            "created_at": "created_at",
        },
    }


def _record_fields(username: Callable[[str], Resolver]) -> dict[str, dict[str, Any]]:
    """调试记录 / 记录逐项明细。"""
    return {
        "commissioning_records": {
            "id": "id",
            "device_id": "device_id",
            "stage_id": "stage_id",
            "stage_name": _stage_name,
            "record_no": "record_no",
            "performed_at": "performed_at",
            "performed_by_name": username("performed_by"),
            "performer_name": "performer_name",
            "result": "result",
            "summary": "summary",
            "device_asset_id": "device_asset_id",
            "created_by_name": username("created_by"),
            "created_at": "created_at",
        },
        "commissioning_record_items": {
            "id": "id",
            "record_id": "record_id",
            "item_no": "item_no",
            "item_name": "item_name",
            "result": "result",
            "note": "note",
            "test_data": "test_data",
            "created_at": "created_at",
        },
    }


def build_fields(username: Callable[[str], Resolver]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for builder in (_project_fields, _device_fields, _record_fields):
        out.update(builder(username))
    return out
