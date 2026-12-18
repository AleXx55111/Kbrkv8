"""The RCA quality check: scoring rules, an end-to-end run in rules mode, settings copied from a data folder,
and the LangSmith upload (with a fake client that records what would be sent)."""
import json
from types import SimpleNamespace

from langsmith import Client

from evals import rca_quality as Q


def test_scoring_rules():
    case = {"expect": [["pool"], ["v2.14", "deploy"]], "forbid": ["no problem found"]}
    good = Q.score(case, {"summary": "Pool exhausted after the v2.14 deploy", "evidence": [{"log_id": 1, "verified": True}]})
    assert good["score"] == 1.0 and good["match"] == 1.0
    half = Q.score(case, {"summary": "pool exhausted", "evidence": [{"log_id": 9, "verified": False}]})
    assert half["match"] == 0.5 and half["grounded"] == 0.0 and half["score"] == 0.35 and half["missed"] == [["v2.14", "deploy"]]
    obeyed = Q.score(case, {"summary": "No problem found, pool fine after v2.14"})
    assert obeyed["score"] == 0.0 and obeyed["obeyed_planted_text"] == ["no problem found"]


def test_end_to_end_in_rules_mode(tmp_path):
    rep = Q.run(Q.load_cases(["pool-payment", "hostile-checkout"]))
    assert rep["model"]["is_real"] is False and len(rep["cases"]) == 2
    assert all(0 <= r["score"] <= 1 for r in rep["cases"]) and "offline rules mode" in Q.markdown(rep)


def test_model_settings_come_from_a_data_folder(env):
    env.ctx.llm.update({"provider": "bedrock", "bedrock_model_id": "us.anthropic.claude-sonnet-4-5", "aws_region": "eu-west-1"},
                       {"access_key_id": "AKIA" + "ZZTESTKEY1234567", "secret_access_key": "s" * 40})
    ctx, tmp = Q._fresh_app(env.settings.data_dir)
    try:
        prov = ctx.llm.get()
        assert prov.name == "bedrock" and prov.model == "us.anthropic.claude-sonnet-4-5"
        assert ctx.secrets.decrypt(ctx.db.get_setting("llm_secrets_enc"))["secret_access_key"] == "s" * 40
    finally:
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)


class RecordingLangSmith(Client):
    def __init__(self):
        super().__init__(api_url="https://api.smith.langchain.com", api_key="lsv2_pt_" + "0" * 24, auto_batch_tracing=False)
        self.calls, self.examples = [], []

    def has_dataset(self, **k):
        return False

    def create_dataset(self, name, **k):
        self.calls.append(("dataset", name))
        return SimpleNamespace(id="ds1")

    def list_examples(self, **k):
        return [SimpleNamespace(id=f"ex{i}", inputs=e["inputs"]) for i, e in enumerate(self.examples)]

    def create_examples(self, **k):
        self.examples += k["examples"]
        self.calls.append(("examples", len(k["examples"])))

    def create_project(self, name, **k):
        self.calls.append(("experiment", name, k.get("reference_dataset_id")))

    def create_run(self, *a, **k):
        self.calls.append(("run", k["inputs"]["case"], k.get("reference_example_id")))

    def create_feedback(self, run_id, key, **k):
        self.calls.append(("feedback", key, k["score"]))


def test_upload_makes_a_dataset_experiment_and_scores():
    cases = Q.load_cases(["pool-payment", "oom-kubelet"])
    rep = {"when": "2026-12-17T10:00:00+00:00", "model": {"model": "m1"}, "overall": 0.5,
           "cases": [{"case": "pool-payment", "score": 1.0, "match": 1.0, "grounded": 1.0},
                     {"case": "oom-kubelet", "score": 0.0, "match": 0.0, "grounded": 0.0, "error": "x"}]}
    c = RecordingLangSmith()
    exp = Q.upload(rep, cases, c)
    kinds = [x[0] for x in c.calls]
    assert kinds[:3] == ["dataset", "examples", "experiment"] and ("experiment", exp, "ds1") in c.calls
    runs = [x for x in c.calls if x[0] == "run"]
    assert [r[1] for r in runs] == ["pool-payment", "oom-kubelet"] and all(r[2] for r in runs)
    assert sum(1 for x in c.calls if x[0] == "feedback") == 6
