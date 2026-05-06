from __future__ import annotations

import argparse
import getpass
import importlib
import json
import os
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from dotenv import load_dotenv


PROJECT_DIR = Path(__file__).resolve().parent
DEFAULT_OUTPUT_DIR = PROJECT_DIR / "outputs"

EXPERIMENT_ORDER = {
    "一": 1,
    "二": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
    "十": 10,
}


def prompt_text(label: str, default: str = "") -> str:
    """读取控制台输入，留空时回退到默认值。"""
    suffix = f" [{default}]" if default else ""
    value = input(f"{label}{suffix}: ").strip()
    return value or default


def prompt_password(label: str, default: str = "") -> str:
    """读取密码输入，留空时回退到默认值。"""
    value = getpass.getpass(f"{label}: ").strip()
    return value or default


def prompt_runtime_config(args: argparse.Namespace) -> dict[str, str]:
    """读取本次运行需要的账号密码和搜索关键词。"""
    webvpn_username = prompt_text("请输入 WebVPN 账号", os.getenv("AHNU_USERNAME", ""))
    webvpn_password = prompt_password("请输入 WebVPN 密码", os.getenv("AHNU_PASSWORD", ""))

    same_oj = prompt_text("OJ 账号密码是否与 WebVPN 相同？(Y/n)", "Y").lower()
    if same_oj in ("", "y", "yes"):
        oj_username = webvpn_username
        oj_password = webvpn_password
    else:
        oj_username = prompt_text("请输入 OJ 账号", os.getenv("OJ_USERNAME", webvpn_username))
        oj_password = prompt_password("请输入 OJ 密码", os.getenv("OJ_PASSWORD", webvpn_password))

    keyword = prompt_text("请输入比赛搜索关键词", args.keyword)
    return {
        "webvpn_username": webvpn_username,
        "webvpn_password": webvpn_password,
        "oj_username": oj_username,
        "oj_password": oj_password,
        "keyword": keyword,
    }


def parse_selection(raw: str, total: int) -> list[int]:
    """解析形如 1,3-5 的选择输入，返回 0-based 下标。"""
    text = raw.strip().lower()
    if text in ("a", "all", "*"):
        return list(range(total))

    selected: set[int] = set()
    for part in raw.split(","):
        token = part.strip()
        if not token:
            continue
        if "-" in token:
            start_text, end_text = token.split("-", 1)
            start = int(start_text)
            end = int(end_text)
            if start > end:
                start, end = end, start
            for index in range(start, end + 1):
                if not 1 <= index <= total:
                    raise ValueError(f"序号超出范围: {index}")
                selected.add(index - 1)
        else:
            index = int(token)
            if not 1 <= index <= total:
                raise ValueError(f"序号超出范围: {index}")
            selected.add(index - 1)

    if not selected:
        raise ValueError("至少选择一场比赛。")
    return sorted(selected)


def choose_contests(contests: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """展示搜索结果，并在控制台选择要爬取的比赛。"""
    print("[INFO] 搜索结果：")
    for index, contest in enumerate(contests, start=1):
        print(f"  [{index}] {contest.get('id', '')} {contest.get('title', '')}")

    while True:
        raw = input("请选择要爬取的比赛（如 1,3-5，或 all）: ").strip()
        try:
            indexes = parse_selection(raw or "all", len(contests))
            return [contests[index] for index in indexes]
        except ValueError as exc:
            print(f"[WARN] 选择无效：{exc}")


def crawl_selected_contests(
    vpn: Any,
    contests: list[dict[str, Any]],
    oj_username: str,
    max_problems_per_contest: int,
    fetch_source_code: bool,
) -> list[dict[str, Any]]:
    """爬取用户选中的比赛详情。"""
    print(f"[4/4] 爬取比赛详情：{len(contests)} 场")
    all_data: list[dict[str, Any]] = []

    for index, contest in enumerate(contests, start=1):
        cid = contest.get("id", "")
        title = contest.get("title", "")
        contest_url = contest.get("url") or vpn._oj_url(f"contest.php?cid={cid}")
        print(f"  - [{index}/{len(contests)}] {cid} {title}")

        detail = vpn.get_contest_detail(contest_url)
        problems_meta = detail.get("problems", [])
        if max_problems_per_contest > 0:
            problems_meta = problems_meta[:max_problems_per_contest]

        entry: dict[str, Any] = {
            "cid": cid,
            "title": detail.get("title") or title,
            "problems": [],
        }

        for problem in problems_meta:
            letter = problem.get("letter", "")
            pid = problem.get("pid", "")
            purl = problem.get("url", "")
            print(f"    [{letter}] {problem.get('title', '')}")
            try:
                problem_detail = vpn.get_problem_detail(purl, cid=cid, pid=pid)
                problem_detail["letter"] = letter
                if not problem_detail.get("title"):
                    problem_detail["title"] = problem.get("title", "")
                if fetch_source_code:
                    source = vpn.get_accepted_source(
                        cid=cid,
                        pid=pid,
                        letter=letter,
                        title=problem.get("title", ""),
                        user_id=oj_username,
                    )
                    if source.get("code"):
                        problem_detail["accepted_source"] = source
                        problem_detail["code"] = source.get("code", "")
                        problem_detail["code_language"] = source.get("language", "")
                        problem_detail["source_url"] = source.get("source_url", "")
                        print("      [源码] 已从结果页抓取 Accepted 代码")
                    else:
                        print("      [源码] 未找到当前用户 Accepted 代码")
                entry["problems"].append(problem_detail)
            except Exception as exc:  # noqa: BLE001
                entry["problems"].append(
                    {
                        "cid": cid,
                        "pid": pid,
                        "letter": letter,
                        "title": problem.get("title", ""),
                        "url": purl,
                        "error": str(exc),
                    }
                )
            time.sleep(0.5)

        all_data.append(entry)

    return all_data


def crawl_oj_data(
    keyword: str,
    page: int,
    webvpn_username: str,
    webvpn_password: str,
    oj_username: str,
    oj_password: str,
    max_problems_per_contest: int,
    fetch_source_code: bool,
    debug: bool,
) -> list[dict[str, Any]]:
    """登录、搜索并爬取用户选中的比赛。"""
    crawler_module = importlib.import_module("爬虫")
    vpn = crawler_module.AHNUWebVPN(debug=debug)

    print("[1/4] 登录 WebVPN...")
    if not vpn.login(username=webvpn_username, password=webvpn_password):
        raise RuntimeError("WebVPN 登录失败，请检查刚刚输入的账号密码。")

    print("[2/4] 登录 OJ...")
    if not vpn.oj_login(user_id=oj_username, password=oj_password):
        raise RuntimeError("OJ 登录失败，请检查刚刚输入的 OJ 账号密码。")

    print(f'[3/4] 搜索比赛："{keyword}"')
    resp = vpn.search_contests(keyword=keyword, page=page)
    contests = vpn.parse_contest_list(resp.text)
    if not contests:
        raise RuntimeError("没有找到比赛，请换一个 keyword，或检查登录状态与页面结构。")

    selected_contests = choose_contests(contests)
    return crawl_selected_contests(
        vpn=vpn,
        contests=selected_contests,
        oj_username=oj_username,
        max_problems_per_contest=max_problems_per_contest,
        fetch_source_code=fetch_source_code,
    )


def safe_filename(value: str) -> str:
    """将字符串转成安全文件名片段。"""
    cleaned = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in value.strip())
    return cleaned[:40] or "untitled"


def save_json_data(data: list[dict[str, Any]], output_dir: Path, keyword: str) -> Path:
    """保存爬取结果。"""
    output_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    path = output_dir / f"crawl_{safe_filename(keyword)}_{timestamp}.json"
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def normalize_md_text(value: Any, fallback: str = "页面未提供") -> str:
    """整理 Markdown 文本，缺失时返回占位。"""
    if value is None:
        return fallback
    text = str(value).replace("\r\n", "\n").replace("\r", "\n").strip()
    return text or fallback


def fenced_block(value: Any, language: str = "bash") -> str:
    """生成 Markdown 代码块。"""
    text = normalize_md_text(value, fallback="")
    fence = "```"
    if "```" in text:
        fence = "````"
    return f"{fence}{language}\n{text}\n{fence}"


def experiment_number(title: str) -> int:
    match = re.search(r"实验([一二三四五六七八九十]+|\d+)", title)
    if not match:
        return 999
    token = match.group(1)
    if token.isdigit():
        return int(token)
    return EXPERIMENT_ORDER.get(token, 999)


def experiment_heading(title: str) -> str:
    """将比赛标题压成“实验八”这类标题。"""
    title = normalize_md_text(title, fallback="实验")
    match = re.search(r"(实验[一二三四五六七八九十\d]+)(?:[-—\s]*(.*))?", title)
    if not match:
        return title
    heading = match.group(1)
    suffix = (match.group(2) or "").strip()
    if suffix and "24网络空间安全" not in suffix and "算法设计与分析" not in suffix:
        return f"{heading} {suffix}"
    return heading


def experiment_token(title: str) -> str:
    match = re.search(r"实验([一二三四五六七八九十]+|\d+)", title)
    if not match:
        return safe_filename(title)
    return f"实验{match.group(1)}"


def code_language(problem: dict[str, Any]) -> str:
    raw = str(problem.get("code_language") or "").lower()
    accepted = problem.get("accepted_source")
    accepted_code = accepted.get("code") if isinstance(accepted, dict) else ""
    code = str(problem.get("code") or accepted_code or "")
    if "python" in raw:
        return "Python"
    if "java" in raw:
        return "Java"
    if "c++" in raw or "g++" in raw or "#include" in code or "using namespace std" in code:
        return "C++"
    if re.search(r"\b#include\s*<", code):
        return "C"
    return "C++"


def strip_source_banner(code: str) -> str:
    """清理 HUSTOJ 源码页自动附带的提交信息注释。"""
    patterns = [
        re.compile(
            r"\s*/\*{10,}\s*"
            r".*?Problem:\s*\d+.*?"
            r"User:\s*.*?"
            r"Language:\s*.*?"
            r"Result:\s*.*?"
            r"Time:.*?"
            r"Memory:.*?"
            r"\*{10,}/\s*",
            re.S,
        ),
        re.compile(r"\s*//\s*Problem:\s*\d+.*?(?:\n//.*?)*\n?", re.S),
    ]

    cleaned = code
    for pattern in patterns:
        cleaned = pattern.sub("", cleaned)
    return cleaned.strip("\r\n")


def problem_code(problem: dict[str, Any]) -> str:
    code = problem.get("code")
    if code:
        return strip_source_banner(str(code).strip("\n"))
    accepted = problem.get("accepted_source")
    if isinstance(accepted, dict) and accepted.get("code"):
        return strip_source_banner(str(accepted["code"]).strip("\n"))
    return ""


def sample_style_frontmatter(contest_title: str) -> str:
    experiment = experiment_token(contest_title)
    date_text = os.getenv("BLOG_DATE") or datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    return "\n".join(
        [
            "---",
            f"title: 算法设计与分析{experiment}",
            "tags:",
            "  - 算法",
            "  - C/C++",
            "categories:",
            "  - 算法设计与分析",
            "abbrlink: 57acf897",
            f"date: {date_text}",
            "---",
        ]
    )


def has_meaningful_problem_content(problem: dict[str, Any]) -> bool:
    fields = ("description", "input", "output", "sample_input", "sample_output", "hint")
    if problem_code(problem):
        return True
    return any(str(problem.get(field) or "").strip() for field in fields)


def build_sample_style_contest_blog(contest: dict[str, Any]) -> str:
    """按样例格式生成单个实验的 Markdown。"""
    contest_title = str(contest.get("title", ""))
    problems = [
        problem
        for problem in contest.get("problems", [])
        if isinstance(problem, dict) and has_meaningful_problem_content(problem)
    ]
    if not problems:
        return ""

    lines: list[str] = [sample_style_frontmatter(contest_title), "", "## OJ作业", ""]
    lines.extend([f"### {experiment_heading(contest_title)}", ""])

    for problem in problems:
        letter = normalize_md_text(problem.get("letter"), fallback="")
        title = normalize_md_text(problem.get("title"), fallback="未命名题目")
        prefix = f"问题 {letter}: " if letter else "问题: "
        lines.extend(
            [
                f"#### {prefix}{title}",
                "",
                (
                    f"时间限制 : {normalize_md_text(problem.get('time_limit'))}  "
                    f"内存限制 : {normalize_md_text(problem.get('memory_limit'))}"
                ),
                "",
                "##### 题目描述",
                "",
                normalize_md_text(problem.get("description")),
                "",
                "###### 输入",
                "",
                normalize_md_text(problem.get("input")),
                "",
                "###### 输出",
                "",
                normalize_md_text(problem.get("output")),
                "",
                "###### 样例输入",
                "",
                fenced_block(problem.get("sample_input"), "bash"),
                "",
                "###### 样例输出",
                "",
                fenced_block(problem.get("sample_output"), "bash"),
                "",
            ]
        )

        hint = str(problem.get("hint") or "").strip()
        if hint:
            lines.extend(["###### 提示", "", normalize_md_text(hint), ""])

        code = problem_code(problem)
        lines.extend(["#### 我的代码", ""])
        if code:
            lines.extend([fenced_block(code, code_language(problem)), ""])
        else:
            lines.extend(["未能从结果页面爬取到已通过代码。", ""])

    return "\n".join(lines).rstrip() + "\n"


def build_sample_style_blogs(crawl_data: list[dict[str, Any]]) -> list[dict[str, str]]:
    """按实验拆分生成多篇 Markdown。"""
    contests = sorted(
        crawl_data,
        key=lambda contest: (
            experiment_number(str(contest.get("title", ""))),
            str(contest.get("cid", "")),
        ),
    )

    blogs: list[dict[str, str]] = []
    for contest in contests:
        content = build_sample_style_contest_blog(contest)
        if not content:
            continue
        blogs.append(
            {
                "content": content,
                "suffix": experiment_token(str(contest.get("title", ""))),
            }
        )
    return blogs


def save_blog(content: str, output_dir: Path, keyword: str, suffix: str) -> Path:
    """保存 Markdown 文章。"""
    output_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    path = output_dir / f"blog_{safe_filename(keyword)}_{safe_filename(suffix)}_{timestamp}.md"
    path.write_text(content + "\n", encoding="utf-8")
    return path


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="AHNU OJ 爬虫与 Markdown 生成器")
    parser.add_argument("--keyword", default="24网络空间安全", help="比赛搜索关键词")
    parser.add_argument("--page", type=int, default=1, help="比赛列表页码")
    parser.add_argument("--output-dir", default=str(DEFAULT_OUTPUT_DIR), help="输出目录")
    parser.add_argument(
        "--max-problems-per-contest",
        type=int,
        default=8,
        help="每场最多爬取题目数，0 表示不限制",
    )
    parser.add_argument("--debug", action="store_true", help="保存爬虫调试 HTML")
    parser.add_argument("--skip-source-code", action="store_true", help="不从结果页爬取 Accepted 源码")
    return parser.parse_args()


def main() -> None:
    load_dotenv(override=True)
    args = parse_args()
    output_dir = Path(args.output_dir).resolve()

    runtime_config = prompt_runtime_config(args)
    keyword = runtime_config["keyword"]

    crawl_data = crawl_oj_data(
        keyword=keyword,
        page=args.page,
        webvpn_username=runtime_config["webvpn_username"],
        webvpn_password=runtime_config["webvpn_password"],
        oj_username=runtime_config["oj_username"],
        oj_password=runtime_config["oj_password"],
        max_problems_per_contest=args.max_problems_per_contest,
        fetch_source_code=not args.skip_source_code,
        debug=args.debug,
    )
    data_path = save_json_data(crawl_data, output_dir, keyword)
    print(f"[OK] 爬取数据已保存：{data_path}")

    print("[INFO] 正在按样例格式分实验生成博客文章...")
    blogs = build_sample_style_blogs(crawl_data)
    if not blogs:
        raise RuntimeError("没有可生成的实验内容：题面、样例和 Accepted 代码都未抓到。")

    for blog in blogs:
        blog_path = save_blog(blog["content"], output_dir, keyword, suffix=blog["suffix"])
        print(f"[OK] 博客文章已保存：{blog_path}")


if __name__ == "__main__":
    main()
