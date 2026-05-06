
import os
import re
import time
import base64
import random
import binascii
from pathlib import Path
from urllib.parse import urlparse, parse_qs

import requests
from bs4 import BeautifulSoup
from dotenv import load_dotenv
from Crypto.Cipher import AES
from Crypto.Util.Padding import pad


# ========== 加载 .env 配置 ==========
# override=True 确保 .env 中的值覆盖系统环境变量
# 注意：Windows 自带 USERNAME 系统变量，因此使用 AHNU_USERNAME 避免冲突
load_dotenv(override=True)
USERNAME = os.getenv('AHNU_USERNAME') or os.getenv('USERNAME', '')
PASSWORD = os.getenv('AHNU_PASSWORD') or os.getenv('PASSWORD', '')
# OJ 账号（默认和 WebVPN 相同，如需单独配置请在 .env 中设置 OJ_USERNAME / OJ_PASSWORD）
OJ_USERNAME = os.getenv('OJ_USERNAME', USERNAME)
OJ_PASSWORD = os.getenv('OJ_PASSWORD', PASSWORD)

SCRIPT_DIR = Path(__file__).parent


# ========== WebVPN URL 编码（网瑞达 AES-128-CFB） ==========
VPN_KEY = b'wrdvpnisthebest!'
VPN_IV  = b'wrdvpnisthebest!'
VPN_KEY_HEX = binascii.hexlify(VPN_IV).decode('utf-8')  # '77726476706e69737468656265737421'


def vpn_encode_host(host: str) -> str:
    """将内网域名编码为 WebVPN 的 AES-128-CFB 加密十六进制串"""
    cipher = AES.new(VPN_KEY, AES.MODE_CFB, iv=VPN_IV, segment_size=128)
    return binascii.hexlify(cipher.encrypt(host.encode('utf-8'))).decode('utf-8')


def vpn_decode_host(cipher_hex: str) -> str:
    """将 WebVPN 加密十六进制串解码回原始域名"""
    cipher = AES.new(VPN_KEY, AES.MODE_CFB, iv=VPN_IV, segment_size=128)
    return cipher.decrypt(binascii.unhexlify(cipher_hex)).decode('utf-8')


def to_vpn_url(ordinary_url: str, vpn_base: str = 'https://webvpn.ahnu.edu.cn') -> str:
    """
    将普通内网 URL 转换为 WebVPN 可访问的 URL

    示例:
      http://dsoj.ahnu.edu.cn/contest.php
        -> https://webvpn.ahnu.edu.cn/http/77726476706e69737468656265737421f4e44e966931605e6b468ca88d1b203b/contest.php
    """
    parsed = urlparse(ordinary_url)
    protocol = parsed.scheme   # 'http' or 'https'
    host = parsed.hostname     # 'dsoj.ahnu.edu.cn'
    port = parsed.port
    path = parsed.path.lstrip('/')
    if parsed.query:
        path += '?' + parsed.query

    if port:
        protocol = f'{protocol}-{port}'

    encrypted = vpn_encode_host(host)
    base = vpn_base.rstrip('/')
    return f'{base}/{protocol}/{VPN_KEY_HEX}{encrypted}/{path}'


def from_vpn_url(vpn_url: str) -> str:
    """将 WebVPN URL 还原为原始内网 URL（调试用）"""
    parts = vpn_url.split('/')
    if len(parts) < 5:
        return vpn_url
    protocol  = parts[3]
    key_cipher = parts[4]
    if len(key_cipher) < 32:
        return vpn_url
    host = vpn_decode_host(key_cipher[32:])
    path = '/'.join(parts[5:])
    if '-' in protocol:
        protocol, port = protocol.split('-', 1)
        host = f'{host}:{port}'
    return f'{protocol}://{host}/{path}'


# ========== CAS 密码加密（AES-CBC，与前端 JS 同款） ==========
_AES_CHARS = 'ABCDEFGHJKMNPQRSTWXYZabcdefhijkmnprstwxyz2345678'


def _random_string(length: int) -> str:
    return ''.join(random.choice(_AES_CHARS) for _ in range(length))


def encrypt_password(pwd: str, salt: str) -> str:
    """CAS 登录页同款：AES-CBC(64 随机前缀 + 明文密码, key=salt, iv=随机 16 字节)"""
    data   = _random_string(64) + pwd
    key    = salt.strip().encode('utf-8')
    iv     = _random_string(16).encode('utf-8')
    cipher = AES.new(key, AES.MODE_CBC, iv)
    return base64.b64encode(cipher.encrypt(pad(data.encode('utf-8'), AES.block_size))).decode('utf-8')


# ========== 常量 ==========
VPN_BASE      = 'https://webvpn.ahnu.edu.cn'
CAS_HOST_HEX  = '77726476706e69737468656265737421f9f352d226386645300d8db9d6562d'  # cas.ahnu.edu.cn through webvpn
LOGIN_PATH    = f'/https/{CAS_HOST_HEX}/authserver/login'
CAPTCHA_PATH  = f'/https/{CAS_HOST_HEX}/authserver/getCaptcha.htl'

OJ_ORIGIN     = 'http://dsoj.ahnu.edu.cn'
OJ_VPN_BASE   = to_vpn_url(OJ_ORIGIN + '/')   # WebVPN 代理后的 OJ 根路径


class AHNUWebVPN:
    """
    AHNU WebVPN 登录会话管理 + HUSTOJ 爬虫

    用法::

        vpn = AHNUWebVPN(debug=False)
        vpn.login()          # 登录 WebVPN (CAS)
        vpn.oj_login()       # 登录 OJ 账号
        resp = vpn.search_contests('24网络空间安全')
        contests = vpn.parse_contest_list(resp.text)
    """

    def __init__(self, debug: bool = False):
        self.debug = debug
        self.session = requests.Session()
        self.session.headers.update({
            'User-Agent': (
                'Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
                'AppleWebKit/537.36 (KHTML, like Gecko) '
                'Chrome/124.0.0.0 Safari/537.36'
            ),
            'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8',
            'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.8',
        })
        self._cas_execution       = None
        self._cas_lt              = None
        self._cas_salt            = None
        self._cas_need_captcha    = False
        self._oj_user_id          = ''

    # ------------------------------------------------------------------
    # 内部工具
    # ------------------------------------------------------------------

    def _oj_url(self, path: str) -> str:
        """将 OJ 相对路径转为完整的 WebVPN 代理 URL"""
        if path.startswith('http'):
            return to_vpn_url(path)
        base = OJ_VPN_BASE.rstrip('/')
        return base + ('/' if not path.startswith('/') else '') + path

    def _save(self, content: str, filename: str):
        """仅在 debug=True 时将响应内容保存到文件"""
        if not self.debug:
            return
        p = SCRIPT_DIR / filename
        p.write_text(content, encoding='utf-8')
        print(f'[DEBUG] 已保存: {p}')

    # ------------------------------------------------------------------
    # WebVPN (CAS) 登录
    # ------------------------------------------------------------------

    def _fetch_cas_params(self) -> bool:
        """GET CAS 登录页面，提取 execution / lt / pwdEncryptSalt"""
        url  = VPN_BASE + LOGIN_PATH
        resp = self.session.get(url, timeout=20)
        resp.raise_for_status()
        self._save(resp.text, 'cas_login_page.html')

        soup = BeautifulSoup(resp.text, 'html.parser')

        def _val(tag_name=None, attrs=None):
            el = soup.find(tag_name, attrs) if tag_name else None
            return el.get('value', '') if el else ''

        self._cas_execution = _val('input', {'name': 'execution'})
        self._cas_lt        = _val('input', {'id': 'lt'})
        self._cas_salt      = _val('input', {'id': 'pwdEncryptSalt'})

        # 备用：用正则从 JS 内提取 salt
        if not self._cas_salt:
            m = re.search(r'id=["\']pwdEncryptSalt["\']\s+value=["\']([^"\']+)["\']', resp.text)
            if m:
                self._cas_salt = m.group(1)

        # 判断是否需要验证码
        # captchaSwitch="1" 表示系统全局开启了验证码
        m_switch = re.search(r'captchaSwitch\s*=\s*["\']([^"\']*)["\']', resp.text)
        if m_switch and m_switch.group(1).strip() == '1':
            self._cas_need_captcha = True
        else:
            m_bad = re.search(r'_badCredentialsCount\s*=\s*(\d+)', resp.text)
            if m_bad and int(m_bad.group(1)) > 0:
                self._cas_need_captcha = True
            else:
                m2 = re.search(r'var\s+needCaptcha\s*=\s*["\']([^"\']*)["\']', resp.text)
                self._cas_need_captcha = bool(m2 and m2.group(1).strip())

        print(f'[CAS] execution: {"(获取到)" if self._cas_execution else "×"}  '
              f'salt: {"(获取到)" if self._cas_salt else "×"}  '
              f'需要验证码: {self._cas_need_captcha}')
        return bool(self._cas_execution and self._cas_salt)

    def _get_cas_captcha(self) -> str:
        url  = VPN_BASE + CAPTCHA_PATH + '?_=' + str(int(time.time() * 1000))
        resp = self.session.get(url, timeout=15)
        if resp.status_code != 200 or len(resp.content) < 100:
            print('[WARN] 验证码获取失败，尝试不填验证码继续')
            return ''
        path = SCRIPT_DIR / 'captcha.jpg'
        path.write_bytes(resp.content)
        print(f'[INFO] 验证码已保存: {path}')
        return input('请输入 WebVPN 验证码: ').strip()

    def _post_cas_login(self, username: str, enc_pwd: str, captcha: str = '') -> requests.Response:
        data = {
            'username':  username,
            'password':  enc_pwd,
            'captcha':   captcha,
            'rememberMe': 'true',
            '_eventId':  'submit',
            'cllt':      'userNameLogin',
            'dllt':      'generalLogin',
            'lt':        self._cas_lt or '',
            'execution': self._cas_execution,
        }
        return self.session.post(
            VPN_BASE + LOGIN_PATH, data=data,
            timeout=20, allow_redirects=True,
        )

    def _is_cas_login_success(self, resp: requests.Response) -> tuple[bool, str]:
        """
        判断 CAS 登录是否成功。
        成功条件：最终落在 webvpn.ahnu.edu.cn 上且不再是 authserver/login 页面。
        """
        url_str = resp.url
        text    = resp.text

        # 仍在 CAS 登录页 = 失败
        if 'authserver/login' in url_str:
            soup = BeautifulSoup(text, 'html.parser')
            for eid in ('msg', 'errorMsg', 'loginErrorTip', 'captchaErrorTip'):
                el = soup.find(id=eid)
                if el and el.get_text(strip=True):
                    return False, el.get_text(strip=True)
            span = soup.find('span', class_='err_text')
            if span and span.get_text(strip=True):
                return False, span.get_text(strip=True)
            if '验证码' in text or 'captcha' in text.lower():
                return False, '验证码错误或需要验证码'
            return False, '账号或密码错误'

        # 落在 webvpn.ahnu.edu.cn 域名下 = 成功
        if 'webvpn.ahnu.edu.cn' in url_str:
            return True, 'WebVPN 登录成功'

        # 出现退出/登出按钮 = 成功
        if '退出' in text or 'logout' in text.lower():
            return True, 'WebVPN 登录成功'

        return False, f'无法判断登录状态，当前 URL: {url_str}'

    def login(self, username: str = '', password: str = '') -> bool:
        """
        登录 WebVPN（通过 CAS 统一认证）。
        未传参数时自动从 .env 读取 USERNAME / PASSWORD。
        """
        username = username or USERNAME
        password = password or PASSWORD
        if not username or not password:
            print('[ERROR] 请在 .env 中配置 USERNAME 和 PASSWORD')
            return False

        print('[INFO] 正在获取 CAS 登录参数...')
        if not self._fetch_cas_params():
            print('[ERROR] 无法获取 CAS 登录所需参数，请检查网络')
            return False

        enc_pwd = encrypt_password(password, self._cas_salt)

        captcha = self._get_cas_captcha() if self._cas_need_captcha else ''

        print('[INFO] 正在提交 CAS 登录...')
        resp = self._post_cas_login(username, enc_pwd, captcha)
        self._save(resp.text, 'cas_login_result.html')

        ok, msg = self._is_cas_login_success(resp)
        if ok:
            print(f'[✓] {msg}')
            return True

        print(f'[WARN] 首次登录: {msg}')

        # 若提示验证码问题，再试一次（正确顺序：先拿新 params，再获取验证码，再提交）
        if '验证码' in msg or not self._cas_need_captcha:
            print('[INFO] 尝试获取验证码后重试...')
            # 必须先重新获取登录参数（拿到新的 execution token），再获取验证码
            # 顺序不能颠倒：验证码与 execution token 绑定同一 session 状态
            if not self._fetch_cas_params():
                return False
            captcha = self._get_cas_captcha()
            if captcha:
                enc_pwd = encrypt_password(password, self._cas_salt)
                resp = self._post_cas_login(username, enc_pwd, captcha)
                self._save(resp.text, 'cas_login_retry.html')
                ok, msg = self._is_cas_login_success(resp)
                if ok:
                    print(f'[✓] {msg}')
                    return True

        print(f'[✗] WebVPN 登录失败: {msg}')
        return False

    # ------------------------------------------------------------------
    # OJ (HUSTOJ) 登录
    # ------------------------------------------------------------------

    def _is_oj_page(self, html: str) -> bool:
        """判断当前页面是 OJ 页（而非 CAS 认证页）"""
        if '统一身份认证' in html or 'authserver' in html:
            return False
        soup  = BeautifulSoup(html, 'html.parser')
        title = soup.title.get_text() if soup.title else ''
        # HUSTOJ 登录页标题通常含 Login 或 OJ
        if 'Login' in title or 'OJ' in title or 'Online Judge' in title:
            return True
        # 存在 login.php 的表单
        if soup.find('form', action=lambda x: x and 'login.php' in x):
            return True
        # 常见 OJ 特征
        if any(k in html for k in ('HUSTOJ', 'Online Judge', 'user_id', 'loginpage')):
            return True
        return False

    def _get_oj_vcode(self) -> str:
        """下载 OJ 验证码图片，等待用户输入"""
        url  = self._oj_url('vcode.php')
        resp = self.session.get(url, timeout=15)
        ct   = resp.headers.get('Content-Type', '')
        if resp.status_code != 200 or 'text/html' in ct or len(resp.content) < 100:
            print('[WARN] OJ 验证码获取失败（可能被 CAS 拦截）')
            return ''
        path = SCRIPT_DIR / 'oj_vcode.jpg'
        path.write_bytes(resp.content)
        print(f'[INFO] OJ 验证码已保存: {path}')
        return input('请输入 OJ 验证码: ').strip()

    def check_oj_login(self) -> bool:
        """访问 OJ 首页，检查是否已登录（存在退出链接）"""
        try:
            resp = self.session.get(self._oj_url('index.php'), timeout=15)
            text = resp.text
            return 'logout.php' in text or '退出' in text
        except requests.RequestException:
            return False

    def oj_login(self, user_id: str = '', password: str = '') -> bool:
        """
        登录 HUSTOJ 账号（在 WebVPN session 已建立的前提下）。
        HUSTOJ 接受明文密码，服务端做 MD5 比对。
        """
        user_id  = user_id  or OJ_USERNAME
        password = password or OJ_PASSWORD
        if not user_id or not password:
            print('[ERROR] 未提供 OJ 账号密码（OJ_USERNAME / OJ_PASSWORD）')
            return False

        if self.check_oj_login():
            self._oj_user_id = user_id
            print('[INFO] OJ 已登录')
            return True

        loginpage_url = self._oj_url('loginpage.php')
        login_url     = self._oj_url('login.php')

        # 获取登录页（确认能访问到 OJ，而非被 CAS 拦截）
        print('[INFO] 正在获取 OJ 登录页...')
        resp = self.session.get(
            loginpage_url, timeout=15,
            headers={'Referer': OJ_VPN_BASE},
        )
        self._save(resp.text, 'oj_loginpage.html')

        if not self._is_oj_page(resp.text):
            print('[ERROR] 无法访问 OJ，疑似被 CAS 重定向，请确认 WebVPN 已登录')
            return False

        need_vcode = ('vcode.php' in resp.text or 'name="vcode"' in resp.text)
        login_data: dict = {'user_id': user_id, 'password': password}

        if need_vcode:
            vcode = self._get_oj_vcode()
            if not vcode:
                return False
            login_data['vcode'] = vcode

        print(f'[INFO] 正在提交 OJ 登录 (user_id={user_id})...')
        resp = self.session.post(
            login_url, data=login_data, timeout=15, allow_redirects=True,
            headers={'Referer': loginpage_url},
        )
        self._save(resp.text, 'oj_login_post.html')

        # HUSTOJ 登录成功返回含 history.go(-2) 的页面，或直接跳转到首页
        if 'history.go' in resp.text:
            # "too weak" 只是密码强度提示弹窗，不影响登录态，继续即可
            if 'too weak' in resp.text:
                print('[WARN] OJ 提示密码强度不足（可忽略，登录仍成功）')
            if self.check_oj_login():
                self._oj_user_id = user_id
                print('[✓] OJ 登录成功')
                return True
            # check_oj_login 访问 index.php 可能被重定向；
            # history.go 本身即为 HUSTOJ 登录成功的标志，直接视为成功
            self._oj_user_id = user_id
            print('[✓] OJ 登录成功（基于 history.go 判断）')
            return True

        if 'index.php' in resp.url:
            if self.check_oj_login():
                self._oj_user_id = user_id
                print('[✓] OJ 登录成功')
                return True

        # 提取错误信息
        soup = BeautifulSoup(resp.text, 'html.parser')
        errors: list[str] = []
        for sel in ('.alert', '.error', '#error', '.errormsg', '.ui.negative.message'):
            for el in soup.select(sel):
                t = el.get_text(strip=True)
                if t:
                    errors.append(t)
        for script in soup.find_all('script'):
            raw = script.string or ''
            m = re.search(r"alert\(['\"](.+?)['\"]\)", raw)
            if m:
                errors.append(m.group(1))

        if errors:
            print(f'[✗] OJ 登录失败: {"; ".join(errors[:3])}')
        else:
            print('[✗] OJ 登录失败，请检查 OJ 账号密码')
        return False

    # ------------------------------------------------------------------
    # 比赛搜索
    # ------------------------------------------------------------------

    def search_contests(self, keyword: str = '', page: int = 1) -> requests.Response:
        """
        搜索 HUSTOJ 比赛列表。

        HUSTOJ 的 contest.php 通常通过 POST 字段 ``search`` 进行过滤；
        同时在 URL 中带 ``page`` 参数翻页。

        :param keyword: 搜索关键词，如 '24网络空间安全'
        :param page:    页码，从 1 开始
        """
        contest_url = self._oj_url('contest.php')
        params = {'page': page}
        headers = {'Referer': OJ_VPN_BASE}

        if keyword:
            # HUSTOJ 多版本兼容：search 是主流参数名，keyword 是部分老版本参数名
            # 同时在 GET params 和 POST body 中传入，覆盖不同实现
            params['search']  = keyword
            params['keyword'] = keyword
            data = {'search': keyword, 'keyword': keyword}
            print(f'[INFO] 搜索比赛: "{keyword}" (page={page})')
            resp = self.session.post(
                contest_url, params=params, data=data,
                timeout=20, headers=headers,
            )
        else:
            print(f'[INFO] 获取比赛列表 (page={page})')
            resp = self.session.get(
                contest_url, params=params,
                timeout=20, headers=headers,
            )

        self._save(resp.text, f'contest_search_p{page}.html')
        print(f'[INFO] contest.php 状态码: {resp.status_code}  URL: {resp.url}')
        return resp

    def parse_contest_list(self, html: str) -> list[dict]:
        """
        解析 HUSTOJ contest.php 的比赛列表。

        HUSTOJ 典型表格结构（列数因模板而异）:
          ID | 标题 | 开始时间 | 结束时间 | 状态 | 公开/私有
        """
        soup     = BeautifulSoup(html, 'html.parser')
        contests = []

        # 先尝试查找带 contest 相关 class/id 的表格，找不到再遍历所有表格
        table = (
            soup.find('table', id=re.compile(r'contest', re.I))
            or soup.find('table', class_=re.compile(r'contest', re.I))
        )
        tables = [table] if table else soup.find_all('table')

        for tbl in tables:
            if not tbl:
                continue
            rows = tbl.find_all('tr')
            if len(rows) <= 1:
                continue

            for row in rows[1:]:
                cols = row.find_all(['td', 'th'])
                if len(cols) < 2:
                    continue

                # 第一列通常是 contest ID（纯数字）
                cid_text = cols[0].get_text(strip=True)
                if not cid_text.isdigit():
                    continue

                # 第二列通常是标题（可能含链接）
                title_td = cols[1]
                a_tag    = title_td.find('a')
                title    = a_tag.get_text(strip=True) if a_tag else title_td.get_text(strip=True)
                href     = a_tag.get('href', '') if a_tag else ''

                # 后续列：时间/状态/权限
                status_info = cols[2].get_text(strip=True) if len(cols) > 2 else ''
                start_time  = cols[3].get_text(strip=True) if len(cols) > 3 else ''
                end_time    = cols[4].get_text(strip=True) if len(cols) > 4 else ''
                private     = ''
                for i in range(min(len(cols), 8), 2, -1):
                    t = cols[i - 1].get_text(strip=True)
                    if t in ('Public', 'Private', '公开', '私有', '0', '1'):
                        private = t
                        break

                contests.append({
                    'id':          cid_text,
                    'title':       title,
                    'status_info': status_info,
                    'start_time':  start_time,
                    'end_time':    end_time,
                    'private':     private,
                    'url':         self._oj_url(href) if href else '',
                    'raw_href':    href,
                })

        return contests

    def get_contest_detail(self, contest_url: str) -> dict:
        """
        获取并解析单个比赛详情页（contest.php?cid=xxx）中的题目列表。

        HUSTOJ 表格列顺序：Y/N | 题号(A/B/C) | 标题 | 来源 | 解决 | 提交

        返回::

            {
                'cid':      '1705',
                'title':    '比赛完整标题',
                'problems': [
                    {'letter': 'A', 'pid': '0', 'title': '...', 'url': '...', 'cid': '1705'},
                    ...
                ]
            }
        """
        resp = self.session.get(
            contest_url, timeout=20,
            headers={'Referer': self._oj_url('contest.php')},
        )
        self._save(resp.text, 'contest_detail.html')

        soup = BeautifulSoup(resp.text, 'html.parser')

        # 比赛 cid
        cid_m = re.search(r'cid=(\d+)', contest_url)
        cid = cid_m.group(1) if cid_m else ''

        # 比赛标题：优先从 h3 取（含比赛名），其次 <title>
        title = ''
        h3 = soup.find('h3')
        if h3:
            title = h3.get_text(strip=True)
            # "作业比赛编号 : 1705 - 实际标题" → 取破折号后的部分
            if ' - ' in title:
                title = title.split(' - ', 1)[1].strip()
        if not title and soup.title:
            title = soup.title.get_text(strip=True)

        result: dict = {'cid': cid, 'title': title, 'problems': []}
        seen_keys: set[tuple[str, str, str]] = set()

        def add_problem(letter: str, prob_title: str, href: str):
            href = (href or '').strip()
            if not href or 'problem.php' not in href:
                return
            pid_m = re.search(r'pid=(\d+)', href)
            pid = pid_m.group(1) if pid_m else ''
            key = (letter.strip(), pid, href)
            if key in seen_keys:
                return
            seen_keys.add(key)
            result['problems'].append({
                'letter': letter.strip(),
                'pid': pid,
                'cid': cid,
                'title': prob_title.strip() or 'AHNU-DS',
                'url': self._oj_url(href),
            })

        # 先扫描所有表格行，兼容不同的比赛列表模板
        for row in soup.find_all('tr'):
            cols = row.find_all(['td', 'th'])
            if not cols:
                continue

            problem_links = [
                link for link in row.find_all('a', href=True)
                if 'problem.php' in link.get('href', '')
            ]
            if not problem_links:
                continue

            letter = ''
            prob_title = ''
            href = ''

            for col in cols:
                text = col.get_text(' ', strip=True)
                if not letter and re.fullmatch(r'[A-Z]', text):
                    letter = text
                for link in col.find_all('a', href=True):
                    link_text = link.get_text(' ', strip=True)
                    if 'problem.php' not in link.get('href', ''):
                        continue
                    if not href:
                        href = link.get('href', '')
                    if re.fullmatch(r'[A-Z]', link_text):
                        letter = letter or link_text
                    elif len(link_text) > len(prob_title):
                        prob_title = link_text

            if not href:
                continue
            if not letter:
                letter = chr(ord('A') + len(result['problems']))
            add_problem(letter, prob_title, href)

        # 再用整页 problem 链接兜底，避免表格结构变化时完全抓空
        if not result['problems']:
            for index, link in enumerate(soup.find_all('a', href=True), start=0):
                href = link.get('href', '')
                if 'problem.php' not in href:
                    continue
                text = link.get_text(' ', strip=True)
                letter = text if re.fullmatch(r'[A-Z]', text) else chr(ord('A') + index)
                add_problem(letter, text, href)

        return result

    def get_problem_detail(self, problem_url: str, cid: str = '', pid: str = '') -> dict:
        """
        爬取 problem.php?cid=X&pid=Y 的题目详情。

        HUSTOJ 使用 Bootstrap panel 布局，各 section heading 文字含：
        Description / Input / Output / Sample Input / Sample Output / Hint

        返回::

            {
                'cid': '1705', 'pid': '0', 'letter': 'A',
                'title': '...', 'time_limit': '1 Sec', 'memory_limit': '128 MB',
                'description': '...', 'input': '...', 'output': '...',
                'sample_input': '...', 'sample_output': '...', 'hint': '...',
                'url': '...',
            }
        """
        resp = self.session.get(problem_url, timeout=20,
                                headers={'Referer': self._oj_url(f'contest.php?cid={cid}')})
        html = resp.text

        # cid / pid from URL if not provided
        if not cid:
            m = re.search(r'cid=(\d+)', problem_url)
            cid = m.group(1) if m else ''
        if not pid:
            m = re.search(r'pid=(\d+)', problem_url)
            pid = m.group(1) if m else ''

        soup = BeautifulSoup(html, 'html.parser')

        # ── 标题 ──────────────────────────────────────────────────────────
        title = ''
        for sel in ('h2.text-center', 'h2', '.problem-title', '#problem-title'):
            el = soup.select_one(sel)
            if el:
                title = el.get_text(strip=True)
                break

        # ── 时间/内存限制 ─────────────────────────────────────────────────
        time_limit, memory_limit = self._extract_problem_limits(soup, html)

        # ── 题面分节提取 ──────────────────────────────────────────────────
        sections = self._extract_problem_sections(soup)

        # 标题兜底
        if not title:
            t = soup.title.get_text(strip=True) if soup.title else ''
            title = t

        detail = {
            'cid':           cid,
            'pid':           pid,
            'title':         title,
            'time_limit':    time_limit,
            'memory_limit':  memory_limit,
            'description':   sections.get('description', ''),
            'input':         sections.get('input', ''),
            'output':        sections.get('output', ''),
            'sample_input':  sections.get('sample_input', ''),
            'sample_output': sections.get('sample_output', ''),
            'hint':          sections.get('hint', ''),
            'url':           problem_url,
        }

        filename = f'problem_c{cid}_p{pid}.html'
        self._save(html, filename)
        return detail

    def _extract_problem_limits(self, soup: BeautifulSoup, html: str) -> tuple[str, str]:
        """从整页文本中提取时间和内存限制，兼容不同 HUSTOJ 模板。"""
        full_text = soup.get_text(" ", strip=True)
        full_text = re.sub(r'\s+', ' ', full_text)
        raw_html = re.sub(r'\s+', ' ', html)

        def pick(patterns: list[str]) -> str:
            for pattern in patterns:
                match = re.search(pattern, full_text, re.I) or re.search(pattern, raw_html, re.I)
                if match:
                    return match.group(1).strip()
            return ''

        time_limit = pick(
            [
                r'Time\s*Limit\s*[:：]?\s*([0-9.]+\s*(?:MS|MSEC|SEC|S|秒|ms|sec))',
                r'时间限制\s*[:：]?\s*([0-9.]+\s*(?:MS|MSEC|SEC|S|秒|ms|sec))',
            ]
        )
        memory_limit = pick(
            [
                r'Memory\s*Limit\s*[:：]?\s*([0-9.]+\s*(?:KB|MB|GB|K|M|G|KiB|MiB|GiB))',
                r'内存限制\s*[:：]?\s*([0-9.]+\s*(?:KB|MB|GB|K|M|G|KiB|MiB|GiB))',
            ]
        )
        return time_limit, memory_limit

    def _extract_problem_sections(self, soup: BeautifulSoup) -> dict:
        """兼容 panel、标题+正文、sampledata 等多种题面结构。"""
        sections: dict[str, str] = {}

        # 1. 标准 panel 结构
        for panel in soup.select('.panel'):
            heading_el = panel.select_one('.panel-heading, .panel-title')
            body_el = panel.select_one('.panel-body')
            if not heading_el or not body_el:
                continue
            section_key = self._classify_problem_heading(heading_el.get_text(" ", strip=True))
            if not section_key:
                continue
            sections.setdefault(section_key, self._extract_section_text(body_el, prefer_pre=section_key.startswith('sample_')))

        # 2. 通用 heading + 后续节点结构
        heading_selector = (
            'h1, h2, h3, h4, h5, h6, legend, dt, caption, '
            '.panel-title, .panel-heading, .section-title, .content-title, '
            '.sampledata-title, .problem-label, strong, b'
        )
        for heading_el in soup.select(heading_selector):
            section_key = self._classify_problem_heading(heading_el.get_text(" ", strip=True))
            if not section_key or sections.get(section_key):
                continue
            body = self._collect_after_heading(heading_el, prefer_pre=section_key.startswith('sample_'))
            if body:
                sections[section_key] = body

        # 3. 样例输入/输出兜底
        if 'sample_input' not in sections or 'sample_output' not in sections:
            pres = [
                pre.get_text("\n", strip=False).strip("\r\n")
                for pre in soup.find_all('pre')
                if pre.get_text(strip=True)
            ]
            if pres:
                sections.setdefault('sample_input', pres[0])
            if len(pres) > 1:
                sections.setdefault('sample_output', pres[1])

        return sections

    def _classify_problem_heading(self, text: str) -> str:
        """将题面中的分节标题归一化为字段名。"""
        normalized = re.sub(r'\s+', ' ', str(text or '')).strip().lower()
        normalized = normalized.strip(':：- ')
        mapping = {
            'description': ('description', '题目描述', '问题描述'),
            'input': ('input', '输入'),
            'output': ('output', '输出'),
            'sample_input': ('sample input', '样例输入', '输入样例'),
            'sample_output': ('sample output', '样例输出', '输出样例'),
            'hint': ('hint', '提示', '说明'),
        }

        for key, aliases in mapping.items():
            for alias in aliases:
                alias_text = alias.lower()
                if normalized == alias_text:
                    return key
        return ''

    def _extract_section_text(self, node, prefer_pre: bool = False) -> str:
        """从一个正文容器中抽文本，样例区优先保留 pre 原样换行。"""
        if prefer_pre:
            pre = node.find('pre')
            if pre and pre.get_text(strip=True):
                return pre.get_text("\n", strip=False).strip("\r\n")
        text = node.get_text("\n", strip=True)
        return text.strip()

    def _collect_after_heading(self, heading_el, prefer_pre: bool = False) -> str:
        """收集标题后的正文内容，直到遇到下一个分节标题。"""
        texts: list[str] = []

        def gather(siblings) -> str:
            local_texts: list[str] = []
            for sibling in siblings:
                name = getattr(sibling, 'name', None)
                if name in ('script', 'style'):
                    continue
                if name and self._classify_problem_heading(sibling.get_text(" ", strip=True)):
                    break
                if prefer_pre and name == 'pre' and sibling.get_text(strip=True):
                    local_texts.append(sibling.get_text("\n", strip=False).strip("\r\n"))
                    continue
                if hasattr(sibling, 'get_text'):
                    text = sibling.get_text("\n", strip=True)
                else:
                    text = str(sibling).strip()
                if text:
                    local_texts.append(text)
            return "\n".join(local_texts).strip()

        texts.append(gather(heading_el.next_siblings))
        if not any(texts) and heading_el.parent is not None:
            texts.append(gather(heading_el.parent.next_siblings))

        merged = "\n".join(text for text in texts if text).strip()
        return merged

    def get_accepted_source(
        self,
        cid: str,
        pid: str = '',
        letter: str = '',
        title: str = '',
        user_id: str = '',
        max_pages: int = 2,
    ) -> dict:
        """
        从结果页查找当前用户在某场比赛某题的 Accepted 提交，并爬取源码。

        HUSTOJ 不同模板对比赛题号筛选的参数值不完全一致：有的使用 A/B/C，
        有的使用 problem.php 中的 pid=0/1/2。这里会按多种组合尝试，拿到
        ``showsource.php?id=...`` 后再抓取源码。
        """
        user_id = user_id or self._oj_user_id or OJ_USERNAME
        if not cid or not user_id:
            return {}

        pid_candidates: list[str] = []
        for value in (letter, pid):
            value = str(value or '').strip()
            if value and value not in pid_candidates:
                pid_candidates.append(value)
        pid_candidates.append('')

        query_candidates: list[dict[str, str]] = []
        for pid_value in pid_candidates:
            query_candidates.append({'cid': cid, 'user_id': user_id, 'jresult': '4', 'pid': pid_value})
        for pid_value in pid_candidates:
            query_candidates.append({'user_id': user_id, 'jresult': '4', 'pid': pid_value})
        query_candidates.append({'cid': cid, 'user_id': user_id, 'jresult': '4'})
        query_candidates.append({'user_id': user_id, 'jresult': '4'})

        seen_status_urls: set[str] = set()
        miss_snapshots: list[tuple[str, str]] = []
        for page in range(1, max_pages + 1):
            for params_base in query_candidates:
                params = {key: value for key, value in params_base.items() if value}
                if page > 1:
                    params['page'] = str(page)

                status_url = self._oj_url('status.php')
                resp = self.session.get(
                    status_url,
                    params=params,
                    timeout=20,
                    headers={'Referer': self._oj_url(f'contest.php?cid={cid}')},
                )
                if resp.url in seen_status_urls:
                    continue
                seen_status_urls.add(resp.url)
                tag = self._status_snapshot_tag(params)
                self._save(resp.text, f'status_c{cid}_{tag}_{page}.html')
                miss_snapshots.append((resp.url, resp.text))

                source_link = self._find_source_link(
                    resp.text,
                    expected_pid=params.get('pid', ''),
                    expected_title=title,
                )
                if not source_link:
                    continue

                source_url = self._oj_url(source_link)
                source = self.get_source_code(source_url)
                if source.get('code'):
                    source.update({
                        'status_url': resp.url,
                        'source_url': source_url,
                    })
                    return source

        self._save_status_miss_snapshots(cid, pid, letter, miss_snapshots)
        return {}

    def _find_source_link(self, html: str, expected_pid: str = '', expected_title: str = '') -> str:
        """在 status.php HTML 中寻找源码链接。"""
        soup = BeautifulSoup(html, 'html.parser')
        source_href_re = re.compile(r'(show(source|code)|viewsource|source)\.php', re.I)
        expected_pid = str(expected_pid or '').strip()
        expected_title = self._normalize_problem_title(expected_title)

        rows = soup.find_all('tr')
        if not rows:
            rows = [soup]

        candidates: list[tuple[int, str]] = []
        for row in rows:
            row_text = row.get_text(' ', strip=True)
            success_markers = ('Accepted', '答案正确', '通过', '正确', 'AC')
            if not any(marker in row_text for marker in success_markers):
                continue
            row_cells = [cell.get_text(' ', strip=True) for cell in row.find_all(['td', 'th'])]
            for link in row.find_all('a', href=True):
                href = link.get('href', '')
                if source_href_re.search(href):
                    score = self._status_row_score(row_text, row_cells, expected_pid, expected_title)
                    candidates.append((score, href))
                    break

        if candidates:
            candidates.sort(key=lambda item: item[0], reverse=True)
            return candidates[0][1]

        for link in soup.find_all('a', href=True):
            href = link.get('href', '')
            if source_href_re.search(href):
                return href
            onclick = link.get('onclick', '')
            raw = f'{href} {onclick}'
            match = re.search(r'((?:show|view)?source\.php\?[^\'"\s)]+)', raw, re.I)
            if match:
                return match.group(1)

        raw_match = re.search(r'((?:show|view)?source\.php\?[^\'"\s<]+)', html, re.I)
        if raw_match:
            return raw_match.group(1)

        return ''

    def _status_row_score(
        self,
        row_text: str,
        row_cells: list[str],
        expected_pid: str,
        expected_title: str,
    ) -> int:
        """给 status.php 中的候选提交打分，优先选对题号/题名的那一行。"""
        score = 0
        normalized_cells = [self._normalize_problem_title(cell) for cell in row_cells]
        normalized_row = self._normalize_problem_title(row_text)

        if expected_pid:
            expected_pid_lower = expected_pid.lower()
            if any(cell.lower() == expected_pid_lower for cell in row_cells):
                score += 5
            elif re.search(rf'(?<![A-Za-z0-9]){re.escape(expected_pid)}(?![A-Za-z0-9])', row_text, re.I):
                score += 3

        if expected_title:
            if any(expected_title and expected_title in cell for cell in normalized_cells):
                score += 6
            elif expected_title in normalized_row:
                score += 4

        return score

    def _normalize_problem_title(self, text: str) -> str:
        """把状态页和题面页标题规整到可比较的形式。"""
        text = re.sub(r'\s+', ' ', str(text or '')).strip().lower()
        text = re.sub(r'\s*-\s*问题\s*-\s*ahnu-ds\s*$', '', text)
        text = re.sub(r'\s*-\s*ahnu-ds\s*$', '', text)
        return text

    def _status_snapshot_tag(self, params: dict[str, str]) -> str:
        """给 status.php 请求参数生成简短文件名标签。"""
        cid = params.get('cid', 'nocid')
        pid = params.get('pid', 'all') or 'all'
        user_id = params.get('user_id', 'nouser')
        return f'{cid}_{pid}_{user_id}'

    def _save_status_miss_snapshots(
        self,
        cid: str,
        pid: str,
        letter: str,
        snapshots: list[tuple[str, str]],
    ) -> None:
        """源码未命中时，保留最后几份 status.php 响应方便排查。"""
        if not snapshots:
            return
        base = f'status_miss_c{cid}_p{pid or letter or "all"}'
        for index, (url, html) in enumerate(snapshots[-3:], start=1):
            payload = f'URL: {url}\n\n{html}'
            path = SCRIPT_DIR / f'{base}_{index}.html'
            path.write_text(payload, encoding='utf-8')
            print(f'[DEBUG] 源码未命中，已保存状态页: {path}')

    def get_source_code(self, source_url: str) -> dict:
        """抓取 showsource.php 页面中的源码和语言。"""
        resp = self.session.get(source_url, timeout=20, headers={'Referer': self._oj_url('status.php')})
        html = resp.text
        self._save(html, 'showsource.html')
        soup = BeautifulSoup(html, 'html.parser')

        code = ''
        for selector in ('pre#source', '#source', 'textarea', 'pre.prettyprint', 'pre'):
            el = soup.select_one(selector)
            if el:
                code = el.get_text('\n', strip=False)
                break

        if not code:
            return {}

        code = self._strip_source_banner(code)

        text = soup.get_text('\n', strip=True)
        language = ''
        m = re.search(r'Language\s*[:：]\s*([^\n\r]+)', text, re.I)
        if m:
            language = m.group(1).strip()

        run_id = ''
        query = parse_qs(urlparse(source_url).query)
        if query.get('id'):
            run_id = query['id'][0]

        return {
            'run_id': run_id,
            'language': language,
            'code': code.strip('\n'),
        }

    def _strip_source_banner(self, code: str) -> str:
        """移除 HUSTOJ showsource 页面自动拼接的提交信息头注释。"""
        patterns = [
            re.compile(
                r'\s*/\*{10,}\s*'
                r'.*?Problem:\s*\d+.*?'
                r'User:\s*.*?'
                r'Language:\s*.*?'
                r'Result:\s*.*?'
                r'Time:.*?'
                r'Memory:.*?'
                r'\*{10,}/\s*',
                re.S,
            ),
            re.compile(
                r'\s*//\s*Problem:\s*\d+.*?(?:\n//.*?)*\n?',
                re.S,
            ),
        ]

        cleaned = code
        for pattern in patterns:
            cleaned = pattern.sub('', cleaned, count=1)
        return cleaned.lstrip('\r\n')

    # ------------------------------------------------------------------
    # 通用请求代理（给外部调用方使用）
    # ------------------------------------------------------------------

    def get(self, url: str, **kwargs) -> requests.Response:
        return self.session.get(url, **kwargs)

    def post(self, url: str, **kwargs) -> requests.Response:
        return self.session.post(url, **kwargs)

    def save_response(self, resp: requests.Response, filename: str):
        """强制保存响应到文件（不受 debug 开关影响，供外部调试）"""
        p = SCRIPT_DIR / filename
        p.write_text(resp.text, encoding='utf-8')
        print(f'[INFO] 已保存: {p}')


# ==========================================================================
# 主程序
# ==========================================================================

import json
from datetime import datetime


def main():
    print('=' * 55)
    print('   AHNU WebVPN + HUSTOJ 爬虫')
    print('=' * 55)

    if not USERNAME or not PASSWORD:
        print('[ERROR] 请先在 .env 中填写账号密码！')
        print('  AHNU_USERNAME=你的学号')
        print('  AHNU_PASSWORD=你的密码')
        print('  OJ_USERNAME=OJ账号（可选，默认同学号）')
        print('  OJ_PASSWORD=OJ密码（可选，默认同密码）')
        return

    vpn = AHNUWebVPN(debug=True)

    # ── 第一步：登录 WebVPN ──────────────────────────────────────────────
    print('\n[步骤 1/3] 登录 WebVPN (CAS 统一认证)')
    if not vpn.login():
        print('\n登录失败，请检查账号密码或验证码。')
        return

    # ── 第二步：登录 OJ ──────────────────────────────────────────────────
    print('\n[步骤 2/3] 登录 HUSTOJ 账号')
    if not vpn.oj_login():
        print('\nOJ 登录失败，请检查 OJ_USERNAME / OJ_PASSWORD。')
        return

    # ── 第三步：搜索比赛 ────────────────────────────────────────────────
    keyword = '24网络空间安全'
    print(f'\n[步骤 3/3] 搜索并爬取所有比赛题目: "{keyword}"')

    resp     = vpn.search_contests(keyword=keyword, page=1)
    contests = vpn.parse_contest_list(resp.text)

    if not contests:
        print('\n未找到任何比赛。')
        print('  可能原因:')
        print('  1. 搜索结果为空（关键词不匹配）')
        print('  2. HTML 结构与解析器不匹配（查看 contest_search_p1.html）')
        print('  3. OJ 登录状态已失效')
        vpn.save_response(resp, f'contest_search_{keyword}.html')
        return

    print(f'\n找到 {len(contests)} 个比赛:\n')
    for c in contests:
        print(f'  [{c["id"]:>5}] {c["title"]}')

    # ── 遍历所有比赛，逐题爬取详情 ──────────────────────────────────────
    all_data: list[dict] = []
    total_problems = 0

    for c in contests:
        cid = c['id']
        contest_url = c['url'] or vpn._oj_url(f'contest.php?cid={cid}')
        print(f'\n{"─"*50}')
        print(f'[比赛 {cid}] {c["title"]}')

        detail = vpn.get_contest_detail(contest_url)
        problems_meta = detail['problems']
        print(f'  题目数量: {len(problems_meta)}')

        contest_entry: dict = {
            'cid':       cid,
            'title':     detail['title'] or c['title'],
            'problems':  [],
        }

        for prob in problems_meta:
            letter = prob['letter']
            pid    = prob['pid']
            purl   = prob['url']
            print(f'  [{letter}] {prob["title"]}  → 爬取中...', end='', flush=True)

            try:
                pdetail = vpn.get_problem_detail(purl, cid=cid, pid=pid)
                pdetail['letter'] = letter
                # 标题兜底：如果 problem.php 取不到，用列表里的标题
                if not pdetail['title']:
                    pdetail['title'] = prob['title']
                contest_entry['problems'].append(pdetail)
                total_problems += 1
                print(f'  ✓  [{pdetail["time_limit"]} / {pdetail["memory_limit"]}]')
            except Exception as e:
                print(f'  ✗  失败: {e}')
                contest_entry['problems'].append({
                    'cid': cid, 'pid': pid, 'letter': letter,
                    'title': prob['title'], 'error': str(e), 'url': purl,
                })

            time.sleep(0.5)  # 礼貌性延迟，避免请求过快

        all_data.append(contest_entry)

    # ── 保存结果 ────────────────────────────────────────────────────────
    out_file = SCRIPT_DIR / f'oj_problems_{datetime.now().strftime("%Y%m%d_%H%M%S")}.json'
    out_file.write_text(
        json.dumps(all_data, ensure_ascii=False, indent=2),
        encoding='utf-8',
    )

    print(f'\n{"="*55}')
    print(f'[完成] 共爬取 {len(all_data)} 场比赛、{total_problems} 道题目')
    print(f'[完成] 结果已保存: {out_file}')


if __name__ == '__main__':
    main()
