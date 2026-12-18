"""One approval per exact finding, proposal and evidence revision."""
from dataclasses import dataclass


@dataclass
class Review:
    version: int = 0
    assignee: str = "unassigned"
    priority: str = "normal"
    status: str = "pending"
    needs_fuji: bool = False

    def key(self, tab):
        return dict(run_id=tab.run_id, id=tab.selected,
                    digest=(tab.proposal or {}).get("digest", ""), evidence_version=self.version)

    def invalidate(self):
        self.version += 1
        if self.status == "accepted":
            self.status = "pending"

    def checked(self, passed, linked):
        self.invalidate()
        if passed and (linked or not self.needs_fuji):
            self.status = "pending"
            self.needs_fuji = False

    def snapshot(self, tab, *, owner, authorized):
        passed = (tab.proposal is not None and (tab.check or {}).get("passed") is True
                  and not self.needs_fuji)
        accepted = self.status == "accepted"
        return dict(key=self.key(tab), assignee=self.assignee, priority=self.priority,
                    status=self.status, can_accept=authorized and passed and not accepted,
                    can_export=owner and passed and accepted)

    def apply(self, tab, args):
        """Caller has checked the actor, connection and session lock."""
        key = args.get("key")
        if (not tab.selected or key != self.key(tab)
                or type(key.get("evidence_version")) is not int):
            return "stale"
        op, value = args.get("op"), args.get("value")
        if op in ("changes", "retest", "fuji", "accept") and any(
                fact["id"] == tab.selected and fact.get("fixable") is False for fact in tab.facts):
            return "unsupported"
        if op == "assign" and value in ("owner", "reviewer", "unassigned"):
            self.assignee = value
        elif op == "priority" and value in ("low", "normal", "high"):
            self.priority = value
        elif op in ("changes", "retest", "fuji"):
            self.invalidate()
            self.status = op
            self.needs_fuji |= op == "fuji"
            tab.check = None
            tab.generation += 1
        elif op == "accept":
            if not self.snapshot(tab, owner=False, authorized=True)["can_accept"]:
                return "forbidden"
            self.status = "accepted"
        else:
            return "invalid"
        return "done"
