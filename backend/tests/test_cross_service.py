"""跨模块业务服务单元测试：验证各数据流函数的正确性。"""
from __future__ import annotations

import pytest

from app.services.cross_service import (
    camera_yielded_observations,
    cross_dashboard,
    disease_triggered_incidents,
    fire_prevention_routes,
    observation_driven_habitats,
    observation_linked_samples,
    report_cross_summary,
    route_illegal_clues,
    route_observations,
)


class TestRouteObservations:
    """巡护路线 → 物种观测 数据流"""

    def test_route_1_has_observations(self):
        """路线A段应有关联的观测记录"""
        records, msg = route_observations(1)
        assert len(records) >= 1
        assert "云顶山脊巡护线A段" in msg

    def test_route_2_has_observations(self):
        """路线B段应有关联的观测记录"""
        records, msg = route_observations(2)
        assert len(records) >= 1
        assert "黑颈鹤" in " ".join(str(r.get("观测物种", "")) for r in records)

    def test_nonexistent_route_returns_empty(self):
        """不存在的路线应返回空列表"""
        records, msg = route_observations(999)
        assert records == []
        assert "不存在" in msg


class TestRouteIllegalClues:
    """巡护路线 → 违法线索 数据流"""

    def test_route_2_has_illegal_clue(self):
        """路线B段应关联已移交与待审两条违法线索"""
        records, msg = route_illegal_clues(2)
        codes = {r["线索编号"] for r in records}
        assert "ILLE-2026-001" in codes
        assert "ILLE-2026-004" in codes
        assert len(records) == 2

    def test_route_1_has_illegal_clue(self):
        """路线A段应有非法采集线索"""
        records, msg = route_illegal_clues(1)
        assert len(records) == 1

    def test_nonexistent_route(self):
        records, msg = route_illegal_clues(999)
        assert records == []


class TestObservationDrivenHabitats:
    """物种观测 → 栖息地评估 数据流"""

    def test_observation_1_drives_habitat(self):
        """川金丝猴观测应驱动栖息地评估"""
        records, msg = observation_driven_habitats(1)
        assert len(records) >= 1
        assert "川金丝猴" in msg

    def test_observation_3_drives_habitat(self):
        """林麝异常观测应驱动评估"""
        records, msg = observation_driven_habitats(3)
        assert len(records) >= 1

    def test_nonexistent_observation(self):
        records, msg = observation_driven_habitats(999)
        assert records == []


class TestObservationLinkedSamples:
    """物种观测 → 样本采集 数据流"""

    def test_observation_1_linked_to_sample(self):
        """川金丝猴观测关联粪便DNA样本"""
        records, msg = observation_linked_samples(1)
        assert len(records) >= 1
        assert records[0]["样本编号"] == "SAMP-2026-001"

    def test_observation_3_linked_to_sample(self):
        """林麝异常观测关联血液样本"""
        records, msg = observation_linked_samples(3)
        assert len(records) >= 1
        assert records[0]["样本编号"] == "SAMP-2026-002"


class TestCameraObservations:
    """红外相机 → 物种观测 数据流"""

    def test_camera_4_yielded_observation(self):
        """相机4应有观测产出（珙桐）"""
        records, msg = camera_yielded_observations(4)
        assert len(records) >= 1

    def test_camera_without_yield(self):
        """无产出的相机不应返回观测"""
        records, msg = camera_yielded_observations(1)
        assert len(records) == 0


class TestFirePreventionRoute:
    """防火监测 → 巡护路线 数据流"""

    def test_fire_1_linked_to_route_1(self):
        """防火记录1应关联路线A段"""
        route, msg = fire_prevention_routes(1)
        assert route is not None
        assert "云顶山脊巡护线A段" in str(route.get("路线名称", ""))

    def test_fire_3_linked_to_archived_route(self):
        """防火记录3关联已废止路线"""
        route, msg = fire_prevention_routes(3)
        assert route is not None

    def test_fire_without_route_returns_none(self):
        route, msg = fire_prevention_routes(999)
        assert route is None


class TestDiseaseIncidents:
    """疫病监测 → 突发事件 数据流"""

    def test_disease_2_triggers_incident(self):
        """川金丝猴疫病应触发突发事件"""
        records, msg = disease_triggered_incidents(2)
        assert len(records) == 1
        assert records[0]["事件类型"] == "野生动物疫病预警"

    def test_disease_without_incident(self):
        records, msg = disease_triggered_incidents(1)
        assert records == []


class TestReportCrossSummary:
    """年度报告 → 多模块汇总 数据流"""

    def test_report_1_has_summary(self):
        """2025年度报告应有跨模块汇总"""
        summary, msg = report_cross_summary(1)
        assert "modules_summary" in summary
        modules_data = summary["modules_summary"]
        assert modules_data["patrol_route"]["total"] >= 3
        assert modules_data["observation"]["species_list"]  # 有物种列表

    def test_report_summary_has_funding_total(self):
        """报告汇总应包含资金总额"""
        summary, msg = report_cross_summary(1)
        assert summary["modules_summary"]["funding"]["allocated"] > 0

    def test_nonexistent_report(self):
        summary, msg = report_cross_summary(999)
        assert summary == {}


class TestCrossDashboard:
    """全局跨模块联动看板"""

    def test_dashboard_has_all_sections(self):
        dash = cross_dashboard()
        assert "route_obs_density" in dash
        assert "habitat_coverage" in dash
        assert "observation_sample_linkage" in dash
        assert "disease_incident_triggers" in dash
        assert "camera_production" in dash
        assert "cross_module_stats" in dash

    def test_dashboard_route_density_sorted(self):
        dash = cross_dashboard()
        densities = dash["route_obs_density"]
        assert len(densities) >= 2
        # 应按关联观测数降序排列
        for i in range(len(densities) - 1):
            assert densities[i]["linked_observations"] >= densities[i + 1]["linked_observations"]

    def test_dashboard_has_cross_links(self):
        dash = cross_dashboard()
        stats = dash["cross_module_stats"]
        assert stats["total_cross_links"] > 0
        assert stats["active_cross_flows"] == 7

    def test_dashboard_disease_triggers(self):
        dash = cross_dashboard()
        triggers = dash["disease_incident_triggers"]
        assert len(triggers) >= 1
        assert any(t["disease_species"] == "川金丝猴" for t in triggers)