import io
import json
from datetime import datetime, timedelta, timezone

from xlsxwriter import Workbook

XLSX_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
REPORT_TIMEZONE = timezone(timedelta(hours=8))
STATUS_LABELS = {"online": "在线", "maintenance": "维护中", "offline": "离线", "pending": "待接入"}
RESULT_LABELS = {
    "healthy": "健康", "maintenance": "维护中", "offline": "离线",
    "pending": "待接入", "alerting": "有活动告警", "unknown": "状态未知",
}


def inspection_result(server):
    status = server.get("status")
    if status == "online":
        return "alerting" if server.get("alerting") else "healthy"
    return status if status in {"maintenance", "offline", "pending"} else "unknown"


def inspection_counts(servers):
    counts = dict.fromkeys(RESULT_LABELS, 0)
    for server in servers:
        counts[inspection_result(server)] += 1
    return counts


def saved_report_summary(row):
    counts = inspection_counts(json.loads(row["snapshot"]) if row["snapshot"] is not None else ())
    counts["healthy"] = row["healthy"]
    return {"id": row["id"], "created": row["created"], "total": row["total"],
            "healthy": row["healthy"], "counts": counts}


def report_date(ts):
    return datetime.fromtimestamp(ts, REPORT_TIMEZONE).replace(tzinfo=None) if ts else None


def inspection_xlsx(report):
    servers = json.loads(report["snapshot"])
    counts = inspection_counts(servers)
    output = io.BytesIO()
    # Asset names and other saved strings are literal workbook values.
    options = {"in_memory": True, "strings_to_formulas": False, "strings_to_urls": False}
    with Workbook(output, options) as book:
        sheet = book.add_worksheet("巡检报告")
        book.set_properties({"title": "服务器巡检报告"})
        sheet.hide_gridlines(2)
        title = book.add_format({"bold": True, "font_size": 18, "bg_color": "#312B50", "font_color": "#FFFFFF"})
        heading = book.add_format({"bold": True, "bg_color": "#EEEAF9", "font_color": "#30264D"})
        count_cell = book.add_format({"bold": True, "font_size": 14, "num_format": "0"})
        date_cell = book.add_format({"num_format": "yyyy-mm-dd hh:mm:ss"})
        percent_cell = book.add_format({"num_format": "0.0%"})
        rate_cell = book.add_format({"num_format": "#,##0.0"})
        labels = ["服务器", "IP / 主机名", "区域", "用途", "采集状态", "活动告警", "巡检结果",
                  "CPU", "内存", "磁盘", "接收 (B/s)", "发送 (B/s)", "最后采样 (UTC+08:00)"]
        widths = [24, 22, 16, 19, 14, 14, 17, 11, 11, 11, 15, 15, 27]
        for col, width in enumerate(widths):
            sheet.set_column(col, col, width)
        sheet.merge_range(0, 0, 0, len(labels) - 1, "服务器巡检报告", title)
        sheet.set_row(0, 34)
        sheet.write("A2", "生成时间 (UTC+08:00)", heading)
        sheet.write("B2", report_date(report["created"]), date_cell)
        summary = [("巡检节点", report["total"]), ("健康", report["healthy"])]
        summary.extend((label, counts[key]) for key, label in RESULT_LABELS.items()
                       if key not in {"healthy", "unknown"} or (key == "unknown" and counts[key]))
        for col, (label, value) in enumerate(summary):
            sheet.write(3, col, label, heading)
            sheet.write(4, col, value, count_cell)
        header_row = 6
        sheet.write_row(header_row, 0, labels, heading)
        sheet.set_row(header_row, 22)
        for i, server in enumerate(servers, header_row + 1):
            sheet.write_row(i, 0, [server.get(field) for field in ("name", "address", "zone", "role")])
            sheet.write_row(i, 4, [STATUS_LABELS.get(server.get("status"), "未知"),
                                  "有" if server.get("alerting") else "无",
                                  RESULT_LABELS[inspection_result(server)]])
            for col, key in enumerate(("cpu", "memory", "disk"), 7):
                if server.get(key) is not None:
                    sheet.write_number(i, col, server[key] / 100, percent_cell)
            for col, key in enumerate(("rx_bps", "tx_bps"), 10):
                if server.get(key) is not None:
                    sheet.write_number(i, col, server[key], rate_cell)
            observed = report_date(server.get("observed"))
            if observed:
                sheet.write_datetime(i, 12, observed, date_cell)
        sheet.autofilter(header_row, 0, header_row + len(servers), len(labels) - 1)
        sheet.freeze_panes(header_row + 1, 0)
    return output.getvalue()
