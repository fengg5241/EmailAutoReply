#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
icecube.asia 浏览器自动化脚本（本地运行）
监听 corporate@acedrive.sg 收到来自 no-reply@acedrive.sg 的邮件，
提取手机号后自动登录 icecube.asia 并打开对应联系人对话页面
"""

import os
import re
import base64
import time
import logging
from email import policy
from email.parser import BytesParser

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

from playwright.sync_api import sync_playwright

# ============================================================
# 配置区域
# ============================================================
SCOPES = ['https://www.googleapis.com/auth/gmail.modify']

FROM_EMAIL = 'no-reply@acedrive.sg'
TO_EMAIL = 'corporate@acedrive.sg'
LABEL_NAME = 'BrowserProcessed'          # 与服务器 auto_reply.py 的 "Replied" 标签不同，避免冲突

ICECUBE_URL = 'https://app.icecube.asia'
ICECUBE_LOGIN_EMAIL = 'sylvia.sun@acedrive.sg'
ICECUBE_LOGIN_PASSWORD = 'Welcomet32026!'
ICECUBE_CONTACTS_URL = 'https://app.icecube.asia/v2/location/vHRuKq6E7ZR7JjHp1lrV/contacts/smart_list/All'

OTP_FROM = 'noreply@app.icecube.asia'
OTP_SUBJECT = 'Login security code'

POLL_INTERVAL = 30    # 秒：轮询新邮件的间隔
OTP_TIMEOUT = 90      # 秒：等待 OTP 邮件的最长时间
AUTH_STATE_FILE = 'icecube_auth.json'   # 保存浏览器登录状态，避免每次重新登录

# ============================================================
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)
logging.getLogger('googleapiclient.discovery_cache').setLevel(logging.ERROR)


# ── Gmail 服务 ───────────────────────────────────────────────

def get_gmail_service(token_file):
    """获取 Gmail API 服务（OAuth2）"""
    creds = None
    creds_file = 'credentials.json'

    if os.path.exists(token_file):
        creds = Credentials.from_authorized_user_file(token_file, SCOPES)

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            logger.info("刷新 Token (%s)...", token_file)
            creds.refresh(Request())
        else:
            logger.info("请在浏览器中授权登录 (%s)...", token_file)
            flow = InstalledAppFlow.from_client_secrets_file(creds_file, SCOPES)
            creds = flow.run_local_server(port=0)
        with open(token_file, 'w') as f:
            f.write(creds.to_json())
        logger.info("Token 已保存至 %s", token_file)

    return build('gmail', 'v1', credentials=creds)


def api_call_with_retry(func, max_retries=3):
    """对 Gmail API 调用加指数退避重试"""
    for attempt in range(max_retries):
        try:
            return func()
        except HttpError as e:
            if e.resp.status >= 500 and attempt < max_retries - 1:
                wait = 2 ** attempt
                logger.warning("Gmail API 临时错误 (%s)，%s 秒后重试...", e.resp.status, wait)
                time.sleep(wait)
            else:
                raise


def get_or_create_label(service, label_name):
    """获取或创建 Gmail 标签"""
    results = api_call_with_retry(
        lambda: service.users().labels().list(userId='me').execute()
    )
    for label in results.get('labels', []):
        if label['name'] == label_name:
            return label['id']

    body = {'name': label_name, 'labelListVisibility': 'labelShow', 'messageListVisibility': 'show'}
    label = api_call_with_retry(
        lambda: service.users().labels().create(userId='me', body=body).execute()
    )
    logger.info("已创建 Gmail 标签: %s", label_name)
    return label['id']


def fetch_email_body(service, msg_id):
    """获取邮件纯文本正文"""
    msg = api_call_with_retry(
        lambda: service.users().messages().get(userId='me', id=msg_id, format='raw').execute()
    )
    raw_data = base64.urlsafe_b64decode(msg['raw'])
    parsed = BytesParser(policy=policy.default).parsebytes(raw_data)

    if parsed.is_multipart():
        for part in parsed.walk():
            if part.get_content_type() == 'text/plain':
                charset = part.get_content_charset() or 'utf-8'
                return part.get_payload(decode=True).decode(charset, errors='replace')
    else:
        charset = parsed.get_content_charset() or 'utf-8'
        return parsed.get_payload(decode=True).decode(charset, errors='replace')
    return ''


def extract_mobile(body):
    """从邮件正文提取手机号（兼容 "Mobile:" 和 "Mobile Number" 两种标签格式）"""
    match = re.search(r'Mobile(?:\s+Number)?[:\s\n\r]+(\+?[\d][\d\s\-]{7,})', body, re.IGNORECASE)
    if match:
        return re.sub(r'[\s\-]', '', match.group(1)).strip()
    return None


# ── OTP 处理 ─────────────────────────────────────────────────

def wait_for_otp_email(sylvia_service, sent_after):
    """轮询等待 OTP 邮件，只接受 sent_after 时间戳之后到达的邮件"""
    query = f'from:{OTP_FROM} subject:"{OTP_SUBJECT}" is:unread after:{sent_after}'
    deadline = time.time() + OTP_TIMEOUT

    while time.time() < deadline:
        results = api_call_with_retry(
            lambda: sylvia_service.users().messages().list(
                userId='me', q=query, maxResults=1
            ).execute()
        )
        messages = results.get('messages', [])

        if messages:
            msg_id = messages[0]['id']
            body = fetch_email_body(sylvia_service, msg_id)

            # 匹配 "login code is 364394" 或正文中第一个 6 位数字
            match = re.search(r'login code.*?is\s+(\d{6})', body, re.IGNORECASE | re.DOTALL)
            if not match:
                match = re.search(r'\b(\d{6})\b', body)

            if match:
                otp = match.group(1)
                # 标记为已读
                _id = msg_id  # 避免 lambda 闭包问题
                api_call_with_retry(
                    lambda: sylvia_service.users().messages().modify(
                        userId='me', id=_id, body={'removeLabelIds': ['UNREAD']}
                    ).execute()
                )
                logger.info("已获取 OTP: %s", otp)
                return otp

        remaining = max(0, int(deadline - time.time()))
        logger.info("等待 OTP 邮件... 剩余 %d 秒", remaining)
        time.sleep(5)

    logger.error("OTP 邮件获取超时（%d 秒）", OTP_TIMEOUT)
    return None


# ── 浏览器自动化 ──────────────────────────────────────────────

def fill_otp_on_page(page, otp):
    """在 OTP 验证页面输入验证码（兼容单框/多框两种布局）"""
    # 优先尝试 data-index 属性（常见于独立 6 格输入框）
    boxes = page.locator('input[data-index]').all()
    if len(boxes) >= 6:
        logger.info("检测到 6 格 OTP 输入框，逐位输入...")
        for i, digit in enumerate(otp[:6]):
            boxes[i].fill(digit)
            page.wait_for_timeout(80)
        return

    # 次选：class 包含 otp/verify 的容器内的 input
    boxes = page.locator('div[class*="otp"] input, div[class*="verify"] input, div[class*="Otp"] input').all()
    if len(boxes) >= 6:
        logger.info("检测到 OTP 容器内输入框，逐位输入...")
        for i, digit in enumerate(otp[:6]):
            boxes[i].fill(digit)
            page.wait_for_timeout(80)
        return

    # 兜底：点击第一个可见输入框，keyboard.type 自动跳格
    logger.info("使用 keyboard.type 输入 OTP...")
    first_input = page.locator('input').first
    first_input.click()
    page.keyboard.type(otp)


def do_login(page, sylvia_service):
    """执行完整的登录流程：邮箱 → 密码 → OTP"""
    logger.info("填写登录邮箱...")
    email_input = page.locator('input[type="email"], input[name="email"]').first
    email_input.wait_for(state='visible', timeout=10000)
    email_input.fill(ICECUBE_LOGIN_EMAIL)
    page.click('button[type="submit"]')
    page.wait_for_timeout(1500)

    # 密码（如果页面分两步显示）
    pwd_input = page.locator('input[type="password"]')
    if pwd_input.count() > 0 and pwd_input.first.is_visible():
        logger.info("填写密码...")
        pwd_input.first.fill(ICECUBE_LOGIN_PASSWORD)
        page.click('button[type="submit"]')
        page.wait_for_timeout(1500)

    # 等待 OTP 输入框出现（兼容多种常见实现）
    logger.info("等待 OTP 验证页面...")
    otp_selector = (
        'input[data-index], '
        'input[maxlength="1"], '
        'input[autocomplete="one-time-code"], '
        'input[inputmode="numeric"], '
        'div[class*="otp"] input, '
        'div[class*="Otp"] input, '
        'div[class*="verify"] input, '
        'div[class*="Verify"] input, '
        'div[class*="security"] input, '
        'div[class*="code"] input'
    )
    try:
        page.wait_for_selector(otp_selector, timeout=25000)
    except Exception:
        page.screenshot(path='debug_otp_page.png')
        with open('debug_otp_page.html', 'w', encoding='utf-8') as f:
            f.write(page.content())
        logger.error(
            "找不到 OTP 输入框，已保存截图 debug_otp_page.png 和页面源码 debug_otp_page.html，"
            "请检查 icecube.asia OTP 页面的实际 HTML 结构"
        )
        raise

    otp = wait_for_otp_email(sylvia_service, sent_after=int(time.time()) - 10)
    if not otp:
        raise RuntimeError("无法获取 OTP 验证码，登录中止")

    fill_otp_on_page(page, otp)

    logger.info("OTP 已输入，等待页面跳转...")
    page.wait_for_url('**/v2/**', timeout=25000)
    logger.info("登录成功")


def open_contact_in_browser(mobile, sylvia_service, playwright_instance):
    """启动浏览器，自动登录，搜索并打开联系人对话页面"""
    storage_state = AUTH_STATE_FILE if os.path.exists(AUTH_STATE_FILE) else None

    browser = playwright_instance.chromium.launch(headless=False)
    context = browser.new_context(storage_state=storage_state)
    page = context.new_page()

    logger.info("打开 icecube.asia（手机号: %s）...", mobile)
    page.goto(ICECUBE_URL, wait_until='domcontentloaded', timeout=30000)
    page.wait_for_timeout(2000)

    # 检测是否需要登录
    needs_login = (
        'login' in page.url.lower()
        or page.locator('input[type="email"], input[name="email"]').count() > 0
    )
    if needs_login:
        logger.info("检测到登录页面，开始登录流程...")
        do_login(page, sylvia_service)
        context.storage_state(path=AUTH_STATE_FILE)
        logger.info("浏览器登录状态已保存至 %s", AUTH_STATE_FILE)

    # 导航到联系人搜索页面
    logger.info("导航到联系人页面...")
    page.goto(ICECUBE_CONTACTS_URL, wait_until='domcontentloaded', timeout=30000)
    page.wait_for_timeout(2000)

    # 在搜索框输入手机号
    logger.info("在搜索框输入手机号: %s", mobile)
    search_input = page.locator(
        'input[placeholder*="Search"], input[placeholder*="search"], input[type="search"]'
    ).first
    search_input.wait_for(state='visible', timeout=15000)
    search_input.fill(mobile)
    page.wait_for_timeout(2500)  # 等待搜索结果加载

    # 点击第一条联系人的名字
    logger.info("点击联系人名字...")
    contact_name = page.locator(
        'table tbody tr:first-child td:first-child a, '
        'table tbody tr:first-child td:first-child, '
        '[class*="contact-name"]:first-child, '
        '[data-testid*="contact"]:first-child'
    ).first
    contact_name.wait_for(state='visible', timeout=10000)
    contact_name.click()

    logger.info("已成功打开联系人对话页面（手机号: %s），浏览器保持开启", mobile)
    # 不关闭 browser / context，由用户手动关闭


# ── 主循环 ────────────────────────────────────────────────────

def process_new_emails(corporate_service, sylvia_service, label_id, playwright_instance):
    """检查新邮件并逐一处理"""
    cutoff = int(time.time()) - 120  # 只处理 2 分钟内的邮件
    query = f'from:{FROM_EMAIL} to:{TO_EMAIL} is:unread -label:{LABEL_NAME} after:{cutoff}'

    try:
        results = api_call_with_retry(
            lambda: corporate_service.users().messages().list(userId='me', q=query).execute()
        )
        messages = results.get('messages', [])

        if not messages:
            logger.info("暂无新邮件")
            return

        logger.info("发现 %d 封新邮件待处理", len(messages))

        for msg in messages:
            msg_id = msg['id']
            try:
                body = fetch_email_body(corporate_service, msg_id)
                mobile = extract_mobile(body)

                if mobile:
                    logger.info("提取到手机号: %s，启动浏览器...", mobile)
                    open_contact_in_browser(mobile, sylvia_service, playwright_instance)
                else:
                    logger.warning("邮件 %s 中未找到手机号，跳过浏览器操作", msg_id)

                # 标记为已处理（添加标签 + 标记已读）
                _id = msg_id
                _lid = label_id
                api_call_with_retry(
                    lambda: corporate_service.users().messages().modify(
                        userId='me',
                        id=_id,
                        body={'addLabelIds': [_lid], 'removeLabelIds': ['UNREAD']}
                    ).execute()
                )
                logger.info("邮件 %s 已标记为已处理", msg_id)
                time.sleep(1)

            except Exception as e:
                logger.error("处理邮件 %s 时出错: %s", msg_id, e)

    except HttpError as e:
        logger.error("搜索邮件时 API 出错: %s", e)
    except Exception as e:
        logger.error("邮件处理循环出错: %s", e)


def main():
    logger.info("=== icecube.asia 浏览器自动化启动 ===")

    logger.info("初始化 Gmail 服务（corporate@acedrive.sg）...")
    corporate_service = get_gmail_service('token_corporate.json')
    logger.info("corporate@acedrive.sg 授权完成")

    logger.info("初始化 Gmail 服务（sylvia.sun@acedrive.sg）...")
    sylvia_service = get_gmail_service('token_sylvia.json')
    logger.info("sylvia.sun@acedrive.sg 授权完成")

    label_id = get_or_create_label(corporate_service, LABEL_NAME)

    p = sync_playwright().start()
    logger.info("开始监控邮件，每 %d 秒轮询一次。按 Ctrl+C 停止。", POLL_INTERVAL)

    try:
        while True:
            process_new_emails(corporate_service, sylvia_service, label_id, p)
            time.sleep(POLL_INTERVAL)
    except KeyboardInterrupt:
        logger.info("程序已停止（Ctrl+C）")
    finally:
        p.stop()


def test_mode():
    """
    测试模式：用模拟邮件正文验证手机号提取，然后直接运行浏览器自动化。
    运行方式：python browser_auto.py --test
    """
    # ── 步骤 1：测试手机号提取 ──────────────────────────────────
    sample_body = """Subject
Get a Quotation

First Name
NURUL

Last Name
AISYAH

Mobile Number
85122870

Email
nurul@example.com
"""
    logger.info("=== 测试模式：验证手机号提取 ===")
    logger.info("模拟邮件正文:\n%s", sample_body)

    mobile = extract_mobile(sample_body)
    if mobile:
        logger.info("✓ 手机号提取成功: %s", mobile)
    else:
        logger.error("✗ 手机号提取失败，请检查正则表达式")
        return

    # ── 步骤 2：初始化 sylvia Gmail 服务（用于 OTP）──────────────
    logger.info("\n=== 初始化 Gmail 服务（sylvia.sun，用于 OTP）===")
    sylvia_service = get_gmail_service('token_sylvia.json')
    logger.info("sylvia.sun@acedrive.sg 授权完成")

    # ── 步骤 3：启动浏览器自动化 ───────────────────────────────
    logger.info("\n=== 启动浏览器，搜索手机号: %s ===", mobile)
    p = sync_playwright().start()
    try:
        open_contact_in_browser(mobile, sylvia_service, p)
        logger.info("测试完成，浏览器保持开启，按 Ctrl+C 退出脚本")
        while True:
            time.sleep(60)
    except KeyboardInterrupt:
        logger.info("测试结束")
    finally:
        p.stop()


if __name__ == '__main__':
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == '--test':
        test_mode()
    else:
        main()
