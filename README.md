# AHNU 校内 OJ 爬虫

一个面向安徽师范大学校内 OJ 的交互式爬虫工具。

它会：

- 通过 WebVPN 登录校内环境
- 登录 AHNU-DS / HUSTOJ
- 按关键词搜索比赛，并在控制台选择要爬取的比赛
- 抓取题面、样例、时间/内存限制
- 尝试从结果页抓取当前账号的 Accepted 代码
- 按实验拆分生成 Markdown

## 环境要求

- Python 3.10+
- 可以正常访问 `https://webvpn.ahnu.edu.cn`

## 安装依赖

```bash
pip install requests beautifulsoup4 python-dotenv pycryptodome
```

## 配置

复制 `.env.example` 为 `.env`：

```bash
copy .env.example .env
```

可选填写：

```env
DEEPSEEK_API_KEY=
```

这些值只是默认值。实际运行时，程序会在控制台再次询问账号、密码和搜索关键词。

## 使用方法

```bash
python core.py
```

运行流程：

1. 输入 WebVPN 账号和密码
2. 选择 OJ 是否与 WebVPN 使用同一套账号密码
3. 输入比赛搜索关键词
4. 在控制台输入要爬取的比赛序号，例如 `1,3-5` 或 `all`
5. 等待生成结果

## 常用参数

```bash
python core.py --help
```

- `--keyword`：默认搜索关键词
- `--page`：比赛列表页码
- `--output-dir`：输出目录
- `--max-problems-per-contest`：每场最多抓取的题目数
- `--debug`：保存调试 HTML
- `--skip-source-code`：不抓取 Accepted 代码

## 输出内容

程序会在 `outputs/` 下生成：

- `crawl_*.json`：原始爬取结果
- `blog_*_实验X_*.md`：按实验拆分的 Markdown

## 注意事项

- WebVPN 和 OJ 可能会要求验证码，程序会在控制台提示输入
- 如果某题没有抓到 Accepted 代码，Markdown 中会保留题面，但代码部分会提示未抓取到
- `.env`、`outputs/`、调试 HTML、验证码图片都已加入 `.gitignore`

## 仓库结构

```text
core.py     交互式入口与 Markdown 生成
爬虫.py      WebVPN / OJ 登录与数据爬取
.env.example 示例配置
```
