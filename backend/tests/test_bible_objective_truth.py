from app.services import bible


def _clean_bible(**overrides):
    payload = {
        "world": {
            "setting": {"value": "末世", "status": "confirmed", "source": "user_input"},
            "world_state_premise": {
                "value": "断电第三天",
                "status": "confirmed",
                "source": "user_input",
            },
        },
        "knowledge_boundaries": {
            "objective_truth": [],
            "protagonist_knowledge": [],
            "reader_knowledge": [],
        },
    }
    payload.update(overrides)
    return bible.normalize_bible(payload)


def test_author_confirmed_truth_is_admitted():
    """作者明确确认的客观真相可以进——它不是 AI 推断。"""
    v0 = _clean_bible(
        knowledge_boundaries={
            "objective_truth": [
                {"value": "手表回溯会消耗使用者的记忆", "status": "confirmed", "source": "user_input"}
            ],
            "protagonist_knowledge": [],
            "reader_knowledge": [],
        }
    )
    assert bible.bible_problems(v0) == []


def test_ai_inferred_mystery_answer_is_rejected():
    """方案 §6 第 6 条：不得将推断的谜底写入 objective_truth。"""
    v0 = _clean_bible(
        knowledge_boundaries={
            "objective_truth": [
                {"value": "末世是外星文明的筛选实验", "status": "proposed", "source": "ai_inferred"}
            ],
            "protagonist_knowledge": [],
            "reader_knowledge": [],
        }
    )
    problems = bible.bible_problems(v0)
    assert any("objective_truth 第 1 条" in p for p in problems)
    assert any("不得写进客观真相" in p for p in problems)


def test_truth_confirmed_by_someone_other_than_author_is_still_rejected():
    """confirmed 但 source 不是 user_input（例如 derived）：那句话不是作者说的。"""
    v0 = _clean_bible(
        knowledge_boundaries={
            "objective_truth": [
                {"value": "末世由两个文明交替造成", "status": "confirmed", "source": "derived"}
            ],
            "protagonist_knowledge": [],
            "reader_knowledge": [],
        }
    )
    assert bible.bible_problems(v0), "derived 的结论不该冒充作者确认"


def test_protagonist_and_reader_knowledge_are_not_restricted():
    """主角认知与读者认知本来就是偏的——限制只针对 objective_truth。"""
    v0 = _clean_bible(
        knowledge_boundaries={
            "objective_truth": [],
            "protagonist_knowledge": [
                {"value": "好友死于寒潮", "status": "proposed", "source": "ai_inferred"}
            ],
            "reader_knowledge": [
                {"value": "末世是筛选实验", "status": "proposed", "source": "ai_inferred"}
            ],
        }
    )
    assert bible.bible_problems(v0) == []


def test_retry_hint_tells_the_model_where_to_move_the_content():
    """回灌的问题文本必须告诉模型内容该挪到哪，否则重试只是再说一遍「不行」。"""
    v0 = _clean_bible(
        knowledge_boundaries={
            "objective_truth": [
                {"value": "末世是外星实验", "status": "proposed", "source": "ai_inferred"}
            ],
            "protagonist_knowledge": [],
            "reader_knowledge": [],
        }
    )
    problems = bible.bible_problems(v0)
    assert any("truth_status" in p for p in problems), problems
