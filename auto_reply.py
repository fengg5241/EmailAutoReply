#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Gmail 自动回复脚本
功能：监控 no-reply@acedrive.sg 发给 corporate@acedrive.sg 的邮件，
自动回复客户（提取 reply-to），并抄送 corporate@acedrive.sg
"""

import os
import base64
import time
import logging
from email.mime.text import MIMEText
from email.utils import parseaddr
from email import policy
from email.parser import BytesParser

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

# ============================================================
# 用户配置区域（请按需修改）
# ============================================================
SCOPES = ['https://www.googleapis.com/auth/gmail.modify']

# 触发条件：发件人、收件人
FROM_EMAIL = 'no-reply@acedrive.sg'       # 测试用，生产改回 no-reply@acedrive.sg
TO_EMAIL = 'corporate@acedrive.sg'    # 测试用，生产改回 corporate@acedrive.sg

# 回复设置
CC_EMAIL = 'corporate@acedrive.sg'          # 测试用，生产改回 corporate@acedrive.sg
LABEL_NAME = 'Replied'
REPLY_SUBJECT_PREFIX = 'Re: '

# 回复正文模板（可自由修改）
REPLY_BODY = """Dear customer,

Thanks for your enquiry. I will contacted you via WhatsApp shortly.

Thank you and regards,
Sylvia
"""

# 日志配置
LOG_LEVEL = logging.INFO

# ============================================================
# 以下为代码实现，一般无需修改
# ============================================================
logging.basicConfig(
    level=LOG_LEVEL,
    format='%(asctime)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)


import logging as _logging
_logging.getLogger('googleapiclient.discovery_cache').setLevel(_logging.ERROR)

def get_gmail_service():
    """获取 Gmail API 服务（使用 OAuth 2.0）"""
    creds = None
    token_file = 'token.json'
    creds_file = 'credentials.json'

    if os.path.exists(token_file):
        creds = Credentials.from_authorized_user_file(token_file, SCOPES)

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            logger.info("刷新 Token...")
            creds.refresh(Request())
        else:
            logger.info("请授权登录...")
            flow = InstalledAppFlow.from_client_secrets_file(creds_file, SCOPES)
            creds = flow.run_local_server(port=0)
        with open(token_file, 'w') as token:
            token.write(creds.to_json())
        logger.info("Token 已保存至 %s", token_file)

    return build('gmail', 'v1', credentials=creds)


def api_call_with_retry(func, max_retries=3):
    """对 Gmail API 调用加指数退避重试（处理 5xx 临时错误）"""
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
    """获取或创建标签"""
    results = api_call_with_retry(
        lambda: service.users().labels().list(userId='me').execute()
    )
    for label in results.get('labels', []):
        if label['name'] == label_name:
            return label['id']

    body = {
        'name': label_name,
        'labelListVisibility': 'labelShow',
        'messageListVisibility': 'show'
    }
    label = api_call_with_retry(
        lambda: service.users().labels().create(userId='me', body=body).execute()
    )
    logger.info("已创建标签: %s", label_name)
    return label['id']


def parse_email(service, msg_id):
    """从原始邮件中提取客户邮箱、原始主题、Message-ID"""
    msg = service.users().messages().get(
        userId='me',
        id=msg_id,
        format='raw'
    ).execute()

    raw_data = base64.urlsafe_b64decode(msg['raw'])
    parsed = BytesParser(policy=policy.default).parsebytes(raw_data)

    # 提取客户邮箱（优先 reply-to）
    reply_to = parsed.get('reply-to')
    if reply_to:
        customer_email = parseaddr(reply_to)[1]
    else:
        from_addr = parsed.get('from')
        customer_email = parseaddr(from_addr)[1] if from_addr else None

    # 提取原始主题
    subject = parsed.get('subject', '')

    # 提取 Message-ID（用于 In-Reply-To / References）
    message_id = parsed.get('message-id', '')

    # 提取 threadId（Gmail 内部线程 ID）
    thread_id = msg.get('threadId', msg_id)

    return customer_email, subject, message_id, thread_id


def send_reply(service, to_email, cc_email, original_subject, original_message_id, thread_id, body):
    """发送回复邮件（带抄送）"""
    reply_subject = original_subject if original_subject.startswith(REPLY_SUBJECT_PREFIX) \
        else REPLY_SUBJECT_PREFIX + original_subject

    msg = MIMEText(body, 'plain', 'utf-8')
    msg['To'] = to_email
    msg['Cc'] = cc_email
    msg['Subject'] = reply_subject
    if original_message_id:
        msg['In-Reply-To'] = original_message_id
        msg['References'] = original_message_id

    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode('utf-8')
    result = api_call_with_retry(
        lambda: service.users().messages().send(
            userId='me',
            body={'raw': raw, 'threadId': thread_id}
        ).execute()
    )

    logger.info("已回复 %s，抄送 %s，主题: %s", to_email, cc_email, reply_subject)
    return result


def main():
    """主函数"""
    try:
        service = get_gmail_service()
    except Exception as e:
        logger.error("Gmail 服务初始化失败: %s", e)
        return

    label_id = get_or_create_label(service, LABEL_NAME)

    # 搜索条件：来自 FROM_EMAIL，发给 TO_EMAIL，未读，且未打标签
    query = f'from:{FROM_EMAIL} to:{TO_EMAIL} is:unread -label:{LABEL_NAME}'

    try:
        results = service.users().messages().list(
            userId='me',
            q=query
        ).execute()
        messages = results.get('messages', [])

        if not messages:
            logger.info("没有需要处理的邮件")
            return

        logger.info("发现 %d 封待处理邮件", len(messages))

        for msg in messages:
            msg_id = msg['id']

            try:
                # 1. 解析邮件
                customer_email, subject, message_id, thread_id = parse_email(service, msg_id)
                if not customer_email:
                    logger.warning("无法提取客户邮箱，跳过 %s", msg_id)
                    continue

                # 2. 发送回复
                send_reply(service, customer_email, CC_EMAIL, subject, message_id, thread_id, REPLY_BODY)

                # 3. 标记为已处理（添加标签 + 标记已读）
                api_call_with_retry(
                    lambda: service.users().messages().modify(
                        userId='me',
                        id=msg_id,
                        body={
                            'addLabelIds': [label_id],
                            'removeLabelIds': ['UNREAD']
                        }
                    ).execute()
                )
                logger.info("已标记邮件 %s 为已处理", msg_id)

                # 避免触发速率限制
                time.sleep(1)

            except HttpError as e:
                logger.error("处理邮件 %s 时 API 出错: %s", msg_id, e)
            except Exception as e:
                logger.error("处理邮件 %s 时发生未知错误: %s", msg_id, e)

    except HttpError as e:
        logger.error("搜索邮件时 API 出错: %s", e)
    except Exception as e:
        logger.error("程序执行出错: %s", e)


if __name__ == '__main__':
    while True:
        main()
        time.sleep(30)
