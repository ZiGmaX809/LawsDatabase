# -*- coding: utf-8 -*-
"""flk_laws 分类定义与检索请求体构建的单元测试（纯本地，无网络请求）。

背景：FLK 于 2026-03-31 改版分类树，「法律」大类由单一 ID 120 拆为 12 个
子节点。这组测试守住两点：分类必须覆盖全部子节点（防止再次因单个 ID
过期而漏抓）、请求体必须完整携带 ID 列表。
"""

from laws_database.sources.flk_laws import LAW_CATEGORIES, build_search_payload


class TestLawCategories:
    """分类定义结构回归测试。"""

    def test_all_categories_use_id_lists(self):
        """每个分类的 flfgCodeId 必须是非空整数列表。"""
        for key, cat in LAW_CATEGORIES.items():
            ids = cat["flfgCodeId"]
            assert isinstance(ids, list), f"分类 {key} 的 flfgCodeId 应为列表"
            assert ids, f"分类 {key} 的 flfgCodeId 不应为空"
            assert all(isinstance(i, int) for i in ids), f"分类 {key} 存在非整数 ID"

    def test_law_category_covers_all_subnodes(self):
        """「法律」分类必须覆盖改版后的全部 12 个子节点。"""
        assert set(LAW_CATEGORIES["law"]["flfgCodeId"]) == {
            110, 120, 130, 140, 150, 155, 160, 170, 180, 190, 195, 200,
        }

    def test_judicial_interpretation_covers_three_sources(self):
        """「司法解释」需同时覆盖最高法(320)/最高检(330)/其他(340)三个子节点。"""
        assert set(LAW_CATEGORIES["judicial_interpretation"]["flfgCodeId"]) == {320, 330, 340}

    def test_category_names_stable(self):
        """分类中文名保持稳定，保证落盘目录与历史数据一致。"""
        names = {k: v["name"] for k, v in LAW_CATEGORIES.items()}
        assert names == {
            "constitution": "宪法",
            "law": "法律",
            "administrative_regulation": "行政法规",
            "supervision_regulation": "监察法规",
            "local_regulation": "地方法规",
            "judicial_interpretation": "司法解释",
        }


class TestBuildSearchPayload:
    """build_search_payload 请求体构建测试。"""

    def test_single_id(self):
        """单 ID 分类应生成只含一个元素的 flfgCodeId 列表。"""
        payload = build_search_payload([100], page=1, page_size=100)
        assert payload["flfgCodeId"] == [100]
        assert payload["pageNum"] == 1
        assert payload["pageSize"] == 100

    def test_multiple_ids_preserved(self):
        """多 ID 分类应完整、按序传入所有子节点 ID。"""
        ids = [110, 120, 130, 140, 150, 155, 160, 170, 180, 190, 195, 200]
        payload = build_search_payload(ids, page=3, page_size=50)
        assert payload["flfgCodeId"] == ids
        assert payload["pageNum"] == 3
        assert payload["pageSize"] == 50

    def test_input_list_not_mutated(self):
        """传入的 ID 列表不应被原地修改（不可变约定）。"""
        ids = [320, 330, 340]
        build_search_payload(ids, page=1, page_size=100)
        assert ids == [320, 330, 340]

    def test_default_filters_empty(self):
        """默认请求不带任何过滤条件（与网页端全量浏览一致）。"""
        payload = build_search_payload([210], page=1, page_size=100)
        assert payload["sxx"] == []
        assert payload["sxrq"] == []
        assert payload["gbrqYear"] == []
        assert payload["searchContent"] == ""
        assert payload["orderByParam"] == {"order": "-1", "sort": ""}
