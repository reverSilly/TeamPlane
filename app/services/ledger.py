"""项目流水清单：收支记录 + 发票凭证。

为什么单独一张表而不是塞进任务/产物：钱和任务不是一回事。任务有验收标准，
流水只有「谁垫的、花了多少、票据在不在」三件事；把它做成任务会逼着人们去
编验收项。这里的规矩只有两条：

* 金额一律按「分」存整数，避免 0.1 + 0.2 这类浮点误差；
* 记账与改账都留对账事件，票据可多人上传、谁都能看，但只有上传者本人与组长能删。
"""
from __future__ import annotations

import csv
import io
import re
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from app.utils import iso, new_id, safe_filename

LEDGER_KINDS = {"expense": "支出", "income": "收入"}
EXPENSE_CATEGORIES = ["设备耗材", "差旅交通", "场地", "软件订阅", "打印材料", "餐饮", "其他"]
INCOME_CATEGORIES = ["项目经费", "报销", "赞助", "其他"]
MAX_AMOUNT_CENTS = 100_000_000  # 一百万元：课程项目够用，也挡住误输入
MAX_RECEIPT_BYTES = 16 * 1024**2


class LedgerService:
    def __init__(self, repository, artifact_dir: str | Path, llm=None) -> None:
        self.repo = repository
        self.artifact_dir = Path(artifact_dir)
        self.llm = llm

    # ------------------------------------------------------------ 基础
    def _member(self, project_id: str, member_id: str) -> dict[str, Any]:
        member = self.repo.require_member(member_id)
        if member["project_id"] != project_id:
            raise PermissionError("这个身份不属于当前项目")
        return member

    def _row(self, entry_id: str) -> dict[str, Any]:
        row = self.repo._one("SELECT * FROM ledger_entries WHERE id=?", (entry_id,))
        if row is None:
            raise KeyError("没有这条流水")
        return row

    def _can_edit(self, entry: dict[str, Any], member: dict[str, Any]) -> bool:
        return member.get("role") == "leader" or entry.get("created_by") == member["id"]

    @staticmethod
    def _amount_cents(payload: dict[str, Any]) -> int:
        if payload.get("amount_cents") is not None:
            try:
                cents = int(payload["amount_cents"])
            except (TypeError, ValueError) as exc:
                raise ValueError("金额要写数字") from exc
        else:
            raw = str(payload.get("amount") or "").replace(",", "").strip()
            if not raw:
                raise ValueError("金额不能为空")
            try:
                cents = int((Decimal(raw) * 100).quantize(Decimal("1")))
            except (InvalidOperation, ValueError) as exc:
                raise ValueError("金额要写数字，例如 128.50") from exc
        if cents <= 0:
            raise ValueError("金额必须大于 0")
        if cents > MAX_AMOUNT_CENTS:
            raise ValueError("金额太大了，请确认单位是元而不是分")
        return cents

    def _clean(self, project_id: str, payload: dict[str, Any], *, actor: dict[str, Any]) -> dict[str, Any]:
        kind = str(payload.get("kind") or "expense").strip()
        if kind not in LEDGER_KINDS:
            raise ValueError("收支类别只能是 income 或 expense")
        title = str(payload.get("title") or "").strip()
        if not title:
            raise ValueError("这条流水要写清楚是什么")
        if len(title) > 120:
            raise ValueError("流水标题最多 120 字")
        category = str(payload.get("category") or "").strip()[:40]
        occurred_on = str(payload.get("occurred_on") or "").strip()[:10]
        if occurred_on and not (len(occurred_on) == 10 and occurred_on[4] == "-" and occurred_on[7] == "-"):
            raise ValueError("日期请用 2026-11-20 这种格式")
        owner_id = str(payload.get("owner_id") or "").strip() or actor["id"]
        owner = self._member(project_id, owner_id)
        return {
            "kind": kind,
            "category": category,
            "title": title,
            "amount_cents": self._amount_cents(payload),
            "occurred_on": occurred_on or iso()[:10],
            "owner_id": owner["id"],
            "owner_name": owner.get("name") or "",
            "note": str(payload.get("note") or "").strip()[:1000],
        }

    # ------------------------------------------------------------ 导入识别
    IMPORT_SYSTEM = (
        "你在帮一个课程小组识别流水账单。只根据给定文本提取记录，不要编造日期、金额或人名。"
        "输出 JSON：{\"rows\": [{\"occurred_on\": \"YYYY-MM-DD\", \"kind\": \"expense 或 income\", "
        "\"category\": \"分类\", \"title\": \"明细\", \"amount\": \"元，字符串\", "
        "\"owner_name\": \"垫付人或经办人，没有就留空\", \"note\": \"备注\"}]}。"
        "分类优先从这些里选：设备耗材、差旅交通、场地、软件订阅、打印材料、餐饮、其他、项目经费、报销、赞助。"
    )

    @staticmethod
    def _normalize_date(value: str) -> str:
        raw = str(value or "").strip().replace("/", "-").replace(".", "-")
        match = re.search(r"(20\d{2})-(\d{1,2})-(\d{1,2})", raw)
        if not match:
            return ""
        return "%s-%02d-%02d" % (match.group(1), int(match.group(2)), int(match.group(3)))

    @staticmethod
    def _normalize_amount(value: Any) -> tuple[str, str]:
        raw = str(value or "").strip().replace(",", "").replace("￥", "").replace("¥", "").replace("元", "")
        negative = raw.startswith("-") or raw.startswith("−")
        raw = raw.lstrip("-−").strip()
        match = re.search(r"\d+(?:\.\d{1,2})?", raw)
        if not match:
            return "", ("expense" if negative else "")
        return match.group(0), ("expense" if negative else "")

    @staticmethod
    def _kind_of(value: str, amount_hint: str = "") -> str:
        raw = str(value or "").strip().lower()
        if any(word in raw for word in ("收入", "进账", "到账", "income", "入账")):
            return "income"
        if any(word in raw for word in ("支出", "花费", "报销", "expense", "付款")):
            return "expense"
        return amount_hint or "expense"

    @staticmethod
    def _category_of(value: str, kind: str) -> str:
        raw = str(value or "").strip()
        options = INCOME_CATEGORIES if kind == "income" else EXPENSE_CATEGORIES
        for option in options:
            if option and option in raw:
                return option
        return raw[:40] if raw and len(raw) <= 40 else "其他"

    def _people(self, project_id: str) -> list[dict[str, Any]]:
        if not project_id:
            return []
        try:
            return self.repo.list_members(project_id)
        except Exception:  # noqa: BLE001 - 只是辅助匹配，项目不存在时留空
            return []

    @staticmethod
    def _guess_owner(text: str, people: list[dict[str, Any]]) -> tuple[str, str]:
        for person in people:
            name = str(person.get("name") or "")
            if name and name in text:
                return person.get("id") or "", name
        return "", ""

    @staticmethod
    def _header_map(row: list[str]) -> dict[str, int] | None:
        names = [str(cell or "").strip().lower() for cell in row]
        mapping: dict[str, int] = {}
        for index, name in enumerate(names):
            if not name:
                continue
            if any(token in name for token in ("日期", "date", "时间")):
                mapping.setdefault("date", index)
            elif any(token in name for token in ("收支", "类型", "方向", "kind")):
                mapping.setdefault("kind", index)
            elif any(token in name for token in ("分类", "类别", "category")):
                mapping.setdefault("category", index)
            elif any(token in name for token in ("金额", "价格", "费用", "amount", "支出金额", "收入金额")):
                mapping.setdefault("amount", index)
            elif any(token in name for token in ("负责人", "经办", "垫付", "owner", "提交人")):
                mapping.setdefault("owner", index)
            elif any(token in name for token in ("明细", "摘要", "说明", "事项", "title", "用途")):
                mapping.setdefault("title", index)
            elif any(token in name for token in ("备注", "note", "凭证")):
                mapping.setdefault("note", index)
        return mapping if "amount" in mapping or "title" in mapping else None

    def _row_from_cells(
        self, cells: list[str], mapping: dict[str, int], people: list[dict[str, Any]]
    ) -> dict[str, Any] | None:
        def cell(key: str) -> str:
            index = mapping.get(key)
            return str(cells[index]).strip() if index is not None and index < len(cells) else ""

        title = cell("title")
        amount, amount_hint = self._normalize_amount(cell("amount"))
        if not amount and not title:
            return None
        kind = self._kind_of(cell("kind") or title, amount_hint)
        owner_id, owner_name = self._guess_owner(" ".join(cells), people)
        explicit_owner = cell("owner")
        if explicit_owner:
            for person in people:
                if explicit_owner == person.get("name") or explicit_owner in str(person.get("name") or ""):
                    owner_id, owner_name = person.get("id") or "", person.get("name") or ""
                    break
            else:
                owner_name = explicit_owner
        return {
            "occurred_on": self._normalize_date(cell("date")),
            "kind": kind,
            "kind_label": LEDGER_KINDS.get(kind, kind),
            "category": self._category_of(cell("category"), kind),
            "title": (title or "未命名" + LEDGER_KINDS.get(kind, "流水"))[:120],
            "amount": amount,
            "owner_id": owner_id,
            "owner_name": owner_name,
            "note": cell("note")[:1000],
        }

    def _rows_from_table(self, text: str, people: list[dict[str, Any]]) -> list[dict[str, Any]]:
        lines = [line for line in text.splitlines() if line.strip()]
        if not lines:
            return []
        sample = "\n".join(lines[:8])
        delimiter = "\t" if "\t" in sample else ("," if "," in sample else "|")
        if delimiter == "|":
            rows = []
            for line in lines:
                if "|" not in line or re.fullmatch(r"[\s|:\-]+", line):
                    continue
                cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
                rows.append(cells)
        else:
            rows = list(csv.reader(io.StringIO(text), delimiter=delimiter))
        if not rows:
            return []
        mapping = self._header_map(rows[0])
        body = rows[1:] if mapping else rows
        if not mapping:
            # 没表头时按最常见的列序猜：日期 | 收支 | 分类 | 明细 | 金额 | 负责人
            mapping = {"date": 0, "kind": 1, "category": 2, "title": 3, "amount": 4, "owner": 5}
        out = []
        for cells in body:
            if not any(str(cell).strip() for cell in cells):
                continue
            joined = " ".join(cells)
            if any(word in joined for word in ("合计", "小计", "总计", "余额")):
                continue
            row = self._row_from_cells([str(cell) for cell in cells], mapping, people)
            if row:
                out.append(row)
        return out

    def _rows_from_lines(self, text: str, people: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out = []
        for line in text.splitlines():
            raw = line.strip()
            if not raw or any(word in raw for word in ("合计", "小计", "总计", "余额")):
                continue
            date = self._normalize_date(raw)
            amounts = re.findall(r"(?<![\d.])(-?\d+(?:\.\d{1,2})?)\s*(?:元|块)?", raw)
            if not date and not amounts:
                continue
            amount, amount_hint = "", ""
            for candidate in reversed(amounts):
                amount, amount_hint = self._normalize_amount(candidate)
                if amount:
                    break
            if not amount:
                continue
            cleaned = re.sub(r"20\d{2}[-/.]\d{1,2}[-/.]\d{1,2}", " ", raw)
            cleaned = re.sub(r"(?<![\d.])-?\d+(?:\.\d{1,2})?\s*(?:元|块)?", " ", cleaned)
            cleaned = re.sub(r"[|,，\t]+", " ", cleaned).strip(" ：:·-—")
            kind = self._kind_of(raw, amount_hint)
            owner_id, owner_name = self._guess_owner(raw, people)
            category = self._category_of(cleaned, kind)
            title = cleaned or ("未命名" + LEDGER_KINDS.get(kind, "流水"))
            out.append({
                "occurred_on": date,
                "kind": kind,
                "kind_label": LEDGER_KINDS.get(kind, kind),
                "category": category,
                "title": title[:120],
                "amount": amount,
                "owner_id": owner_id,
                "owner_name": owner_name,
                "note": "",
            })
        return out

    def _rows_with_llm(self, text: str) -> list[dict[str, Any]]:
        if not self.llm or not getattr(self.llm, "enabled", False):
            return []
        try:
            payload = self.llm.json(
                system=self.IMPORT_SYSTEM,
                user=text[:8000],
                schema_hint={"rows": [{"occurred_on": "string", "kind": "string", "category": "string",
                                      "title": "string", "amount": "string", "owner_name": "string", "note": "string"}]},
            )
        except Exception:  # noqa: BLE001 - 模型失败就退回规则解析
            return []
        rows = payload.get("rows") if isinstance(payload, dict) else None
        if not isinstance(rows, list):
            return []
        out = []
        for item in rows:
            if not isinstance(item, dict):
                continue
            amount, amount_hint = self._normalize_amount(item.get("amount"))
            title = str(item.get("title") or "").strip()
            if not amount or not title:
                continue
            kind = self._kind_of(str(item.get("kind") or ""), amount_hint)
            out.append({
                "occurred_on": self._normalize_date(str(item.get("occurred_on") or "")),
                "kind": kind,
                "kind_label": LEDGER_KINDS.get(kind, kind),
                "category": self._category_of(str(item.get("category") or ""), kind),
                "title": title[:120],
                "amount": amount,
                "owner_id": "",
                "owner_name": str(item.get("owner_name") or "").strip()[:40],
                "note": str(item.get("note") or "").strip()[:1000],
            })
        return out

    def parse_import(
        self, filename: str, text: str, *, project_id: str = ""
    ) -> tuple[list[dict[str, Any]], str]:
        """把一份流水文件识别成候选条目。只读不写，返回 (rows, note)。"""
        raw = (text or "").strip()
        if not raw:
            return [], "这个文件没有可读正文（可能是扫描件或图片，先转成文本或表格再试）。"
        people = self._people(project_id)
        rows = self._rows_with_llm(raw)
        note = "由模型识别" if rows else ""
        if not rows:
            rows = self._rows_from_table(raw, people)
            note = "按表格结构识别" if rows else ""
        if not rows:
            rows = self._rows_from_lines(raw, people)
            note = "按日期与金额识别" if rows else ""
        # 补负责人：模型只给名字时映射回成员 id。
        by_name = {str(p.get("name") or ""): p for p in people}
        seen: set[tuple[str, str, str, str]] = set()
        clean_rows = []
        for row in rows:
            if not row.get("owner_id") and row.get("owner_name") in by_name:
                row["owner_id"] = by_name[row["owner_name"]].get("id") or ""
            key = (row.get("occurred_on") or "", row.get("title") or "", row.get("amount") or "", row.get("kind") or "")
            if key in seen:
                continue
            seen.add(key)
            clean_rows.append(row)
        if not clean_rows:
            return [], "没有识别出可入账的条目；请确认文件里有日期、金额和明细。"
        return clean_rows[:200], (note + "，共 %d 条，逐条确认后再入账。" % len(clean_rows))

    # ------------------------------------------------------------ 读
    def _receipts(self, entry_id: str) -> list[dict[str, Any]]:
        return self.repo._all(
            "SELECT * FROM ledger_receipts WHERE entry_id=? ORDER BY created_at ASC", (entry_id,)
        )

    def entries(self, project_id: str) -> list[dict[str, Any]]:
        self.repo.require_project(project_id)
        rows = self.repo._all(
            "SELECT * FROM ledger_entries WHERE project_id=? ORDER BY occurred_on DESC, created_at DESC",
            (project_id,),
        )
        for row in rows:
            row["kind_label"] = LEDGER_KINDS.get(row["kind"], row["kind"])
            row["amount"] = round((row.get("amount_cents") or 0) / 100, 2)
            row["receipts"] = self._receipts(row["id"])
        return rows

    def overview(self, project_id: str, member_id: str | None = None) -> dict[str, Any]:
        if member_id:
            self._member(project_id, member_id)
        rows = self.entries(project_id)
        income = sum(r["amount_cents"] for r in rows if r["kind"] == "income")
        expense = sum(r["amount_cents"] for r in rows if r["kind"] == "expense")
        buckets: dict[tuple[str, str], dict[str, Any]] = {}
        for row in rows:
            key = (row["kind"], row.get("category") or "未分类")
            bucket = buckets.setdefault(
                key, {"kind": key[0], "category": key[1], "amount_cents": 0, "count": 0}
            )
            bucket["amount_cents"] += row["amount_cents"]
            bucket["count"] += 1
        by_category = sorted(buckets.values(), key=lambda b: b["amount_cents"], reverse=True)
        for bucket in by_category:
            bucket["amount"] = round(bucket["amount_cents"] / 100, 2)
            bucket["kind_label"] = LEDGER_KINDS.get(bucket["kind"], bucket["kind"])
        return {
            "entries": rows,
            "categories": {"expense": EXPENSE_CATEGORIES, "income": INCOME_CATEGORIES},
            "summary": {
                "count": len(rows),
                "income_cents": income,
                "expense_cents": expense,
                "balance_cents": income - expense,
                "income": round(income / 100, 2),
                "expense": round(expense / 100, 2),
                "balance": round((income - expense) / 100, 2),
                "receipts": sum(len(r["receipts"]) for r in rows),
                "by_category": by_category,
            },
        }

    # ------------------------------------------------------------ 写
    def add(self, project_id: str, member_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        actor = self._member(project_id, member_id)
        fields = self._clean(project_id, payload, actor=actor)
        entry_id = new_id("led")
        now = iso()
        self.repo._write(
            """
            INSERT INTO ledger_entries
              (id, project_id, kind, category, title, amount_cents, occurred_on,
               owner_id, owner_name, note, created_by, created_by_name, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                entry_id, project_id, fields["kind"], fields["category"], fields["title"],
                fields["amount_cents"], fields["occurred_on"], fields["owner_id"],
                fields["owner_name"], fields["note"], actor["id"], actor.get("name") or "",
                now, now,
            ),
        )
        self.repo.add_event(
            project_id=project_id,
            event_type="ledger.entry_added",
            actor=f"human:{member_id}",
            payload={"entry_id": entry_id, "title": fields["title"], "amount_cents": fields["amount_cents"]},
        )
        return self._row(entry_id)

    def update(self, entry_id: str, member_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        entry = self._row(entry_id)
        member = self._member(entry["project_id"], member_id)
        if not self._can_edit(entry, member):
            raise PermissionError("只有记账人本人或组长能改这条流水")
        merged = {
            "kind": payload.get("kind", entry["kind"]),
            "category": payload.get("category", entry["category"]),
            "title": payload.get("title", entry["title"]),
            "amount_cents": payload.get("amount_cents", entry["amount_cents"]),
            "occurred_on": payload.get("occurred_on", entry["occurred_on"]),
            "owner_id": payload.get("owner_id", entry["owner_id"]),
            "note": payload.get("note", entry["note"]),
        }
        # 界面按「元」提交（amount），脚本按「分」提交（amount_cents）。
        # 两者都给时以 amount_cents 为准；只给 amount 就必须让 _amount_cents 去解析元。
        if payload.get("amount") is not None and payload.get("amount_cents") is None:
            merged.pop("amount_cents", None)
            merged["amount"] = payload["amount"]
        fields = self._clean(entry["project_id"], merged, actor=member)
        self.repo._write(
            """
            UPDATE ledger_entries SET kind=?, category=?, title=?, amount_cents=?, occurred_on=?,
              owner_id=?, owner_name=?, note=?, updated_at=? WHERE id=?
            """,
            (
                fields["kind"], fields["category"], fields["title"], fields["amount_cents"],
                fields["occurred_on"], fields["owner_id"], fields["owner_name"], fields["note"],
                iso(), entry_id,
            ),
        )
        self.repo.add_event(
            project_id=entry["project_id"],
            event_type="ledger.entry_updated",
            actor=f"human:{member_id}",
            payload={"entry_id": entry_id, "title": fields["title"]},
        )
        return self._row(entry_id)

    def delete(self, entry_id: str, member_id: str) -> None:
        entry = self._row(entry_id)
        member = self._member(entry["project_id"], member_id)
        if not self._can_edit(entry, member):
            raise PermissionError("只有记账人本人或组长能删这条流水")
        receipts = self._receipts(entry_id)
        self.repo._write("DELETE FROM ledger_receipts WHERE entry_id=?", (entry_id,))
        self.repo._write("DELETE FROM ledger_entries WHERE id=?", (entry_id,))
        for receipt in receipts:
            try:
                Path(receipt["content_path"]).unlink(missing_ok=True)
            except OSError:  # pragma: no cover - 文件删不掉不影响记账
                pass
        self.repo.add_event(
            project_id=entry["project_id"],
            event_type="ledger.entry_deleted",
            actor=f"human:{member_id}",
            payload={"entry_id": entry_id, "title": entry.get("title") or ""},
        )

    # ------------------------------------------------------------ 票据
    def attach_receipt(
        self, entry_id: str, member_id: str, filename: str, raw: bytes
    ) -> dict[str, Any]:
        entry = self._row(entry_id)
        member = self._member(entry["project_id"], member_id)
        if not raw:
            raise ValueError("这个文件是空的")
        if len(raw) > MAX_RECEIPT_BYTES:
            raise ValueError("票据文件不能超过 16 MiB")
        directory = self.artifact_dir / entry["project_id"] / "ledger" / entry_id
        directory.mkdir(parents=True, exist_ok=True)
        target = directory / f"{new_id('r')}_{safe_filename(filename)}"
        target.write_bytes(raw)
        receipt_id = new_id("rcp")
        self.repo._write(
            """
            INSERT INTO ledger_receipts
              (id, entry_id, project_id, filename, content_path, size_bytes,
               uploaded_by, uploaded_by_name, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                receipt_id, entry_id, entry["project_id"], safe_filename(filename),
                str(target), len(raw), member["id"], member.get("name") or "", iso(),
            ),
        )
        self.repo.add_event(
            project_id=entry["project_id"],
            event_type="ledger.receipt_added",
            actor=f"human:{member_id}",
            payload={"entry_id": entry_id, "filename": safe_filename(filename)},
        )
        return self.receipt(receipt_id)

    def receipt(self, receipt_id: str) -> dict[str, Any]:
        row = self.repo._one("SELECT * FROM ledger_receipts WHERE id=?", (receipt_id,))
        if row is None:
            raise KeyError("没有这张票据")
        return row

    def delete_receipt(self, receipt_id: str, member_id: str) -> None:
        receipt = self.receipt(receipt_id)
        member = self._member(receipt["project_id"], member_id)
        if member.get("role") != "leader" and receipt.get("uploaded_by") != member["id"]:
            raise PermissionError("只有上传者本人或组长能删这张票据")
        self.repo._write("DELETE FROM ledger_receipts WHERE id=?", (receipt_id,))
        try:
            Path(receipt["content_path"]).unlink(missing_ok=True)
        except OSError:  # pragma: no cover
            pass

    def receipt_path(self, receipt_id: str) -> tuple[Path, str]:
        receipt = self.receipt(receipt_id)
        path = Path(receipt["content_path"]).resolve()
        root = (self.artifact_dir / receipt["project_id"] / "ledger").resolve()
        if not path.is_file() or not path.is_relative_to(root):
            raise KeyError("本机没有这张票据的正文")
        return path, receipt["filename"]
