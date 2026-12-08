"""Case workflow shared by the HTTP routes."""

from uuid import uuid4

from .catalog import ALL_LIBRARY_SCOPE
from .features import describe
from .geometry import parse_sketch
from .matcher import OfflineMatcher, Reference
from .samples import TAXA, trials


class DeskError(ValueError):
    def __init__(self, message, status=400):
        self.status = status
        super().__init__(message)


def title_of(value, fallback):
    if value is None or value == "":
        return fallback
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > 80:
        raise DeskError("标题应为 1 至 80 个字符。")
    return value.strip()


class Desk:
    def __init__(self, store, adapter=None):
        self.store = store
        self.adapter = adapter if adapter is not None else OfflineMatcher()

    def bootstrap(self):
        refs = self.store.snapshot()
        return {
            "taxa": TAXA, "trials": trials(), "reference_count": len(refs),
            "references": self.store.reference_index(),
            "cabinets": self.store.cabinets(),
            "cases": self.store.cases(),
        }

    def load(self, case_id):
        case = self.store.get_case(case_id)
        if case is None:
            raise DeskError("找不到这张观察稿。", 404)
        return case

    def resolve_scope(self, requested):
        """Turn an incoming scope request into an immutable judgement snapshot."""
        if requested is None or requested == "":
            return dict(ALL_LIBRARY_SCOPE), None
        if not isinstance(requested, list) or not all(isinstance(item, str) for item in requested):
            raise DeskError("判读范围须为展柜编号列表，或留空使用全馆参照。")
        cabinet_ids = list(dict.fromkeys(requested))
        if not cabinet_ids:
            return dict(ALL_LIBRARY_SCOPE), None
        if len(cabinet_ids) > 50:
            raise DeskError("一次判读最多选择 50 个展柜。")
        titles = self.store.cabinet_titles(cabinet_ids)
        missing = [item for item in cabinet_ids if item not in titles]
        if missing:
            raise DeskError("有展柜已不在柜单中，请重新选择判读范围。", 404)
        return {"mode": "cabinets",
                "cabinets": [{"id": item, "title": titles[item]} for item in cabinet_ids]}, cabinet_ids

    def analyze(self, case, *, scope_request=None, new=False):
        profile = describe(parse_sketch(case["sketch"]))
        scope, cabinet_ids = self.resolve_scope(scope_request)
        refs = self.store.snapshot(cabinet_ids)
        answer = self.adapter.rank(profile, refs)
        verdict_id = uuid4().hex
        self.store.save_verdict(case, verdict_id, answer, [ref.id for ref in refs], scope, new=new)
        return {**self.load(case["id"]), "active_verdict": verdict_id}

    def submit(self, sketch, title, scope=None):
        valid = parse_sketch(sketch)
        case = {"id": uuid4().hex, "title": title_of(title, "未命名观察"), "sketch": valid.wire()}
        return self.analyze(case, scope_request=scope, new=True)

    def rerun(self, case_id, scope=None):
        return self.analyze(self.load(case_id), scope_request=scope)

    def enroll(self, case_id, taxon, title):
        if not isinstance(taxon, str) or taxon not in TAXA:
            raise DeskError("请选择展馆内的标本类。")
        case = self.load(case_id)
        ref = Reference(uuid4().hex, taxon, title_of(title, case["title"]), case["sketch"])
        record, added = self.store.add_reference(ref, case_id)
        if not added and record["taxon"] != taxon:
            raise DeskError("这张观察稿已补录到其他类。", 409)
        return {"reference": record, "added": added, "case": self.load(case_id)}

    # --- cabinet roster -------------------------------------------------

    def create_cabinet(self, title):
        cabinet_id = uuid4().hex
        self.store.add_cabinet(cabinet_id, title_of(title, "未命名展柜"))
        return {"cabinet": self._cabinet(cabinet_id)}

    def _cabinet(self, cabinet_id):
        return next((item for item in self.store.cabinets() if item["id"] == cabinet_id), None)

    def rename_cabinet(self, cabinet_id, title):
        if not self.store.rename_cabinet(cabinet_id, title_of(title, "未命名展柜")):
            raise DeskError("找不到这个展柜。", 404)
        return {"cabinet": self._cabinet(cabinet_id)}

    def remove_cabinet(self, cabinet_id):
        if not self.store.remove_cabinet(cabinet_id):
            raise DeskError("找不到这个展柜。", 404)
        return {"removed": cabinet_id, "cabinets": self.store.cabinets()}

    def set_membership(self, cabinet_id, ref_id, joined):
        if not isinstance(joined, bool):
            raise DeskError("归属状态须为是或否。")
        if not self._cabinet(cabinet_id):
            raise DeskError("找不到这个展柜。", 404)
        if not self.store.reference_exists(ref_id):
            raise DeskError("找不到这张参照原图。", 404)
        self.store.set_membership(cabinet_id, ref_id, joined)
        return {"cabinet": self._cabinet(cabinet_id)}
