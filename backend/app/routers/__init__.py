"""业务路由汇总：所有模块共用一套资源路由，由领域服务完成分派。"""
from __future__ import annotations

from app.routers import cross, migration, resource, storage

# 固定前缀的路由必须排在 resource 的 /{module} 动态路由之前，
# 否则 /api/migration/*、/api/storage/* 会被当成业务模块。
ROUTERS = [cross, migration, storage, resource]