Gmail 自动回复脚本 - 完整需求文档与代码
1. 业务背景
Ace Drive 租车公司使用 Gmail 处理客户咨询。目前业务流程如下：

系统邮箱 no-reply@acedrive.sg 会同时发送邮件给：

客户（客户邮箱在 reply-to 字段中）

公司公共邮箱 corporate@acedrive.sg

我的邮箱 sylvia.sun@acedrive.sg 可以收到发送到 corporate@acedrive.sg 的邮件

需求：当我的邮箱收到这类咨询邮件时，需要：

自动回复客户（提取 reply-to 中的客户邮箱）

抄送 corporate@acedrive.sg 留底

标记该邮件为"已处理"，防止重复回复

2. 邮件示例
收到的原始邮件（来自 no-reply@acedrive.sg）：

from: Ace Drive Website no-reply@acedrive.sg
reply-to: mpraveenprasath@gmail.com
to: corporate@acedrive.sg
subject: AD - Yearly Lease - Praveen Prasath Manickasundaram - Honda Vezel X

期望的回复邮件：

to: mpraveenprasath@gmail.com
cc: corporate@acedrive.sg
subject: Re: AD - Yearly Lease - Praveen Prasath Manickasundaram - Honda Vezel X
body: [固定回复模板]

3. 技术方案
使用 Gmail API + Python 实现，部署为定时任务（每分钟执行一次）。

核心逻辑：

搜索符合条件且未处理的邮件

解析 reply-to 提取客户邮箱

发送回复并抄送 corporate@acedrive.sg

标记为"已自动回复"（加标签 + 标为已读）

4. 完整代码（可直接运行）
以下是完整的 Python 单文件脚本，复制后保存为 auto_reply.py 即可使用。

#!/usr/bin/env python3

-- coding: utf-8 --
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

============================================================
用户配置区域（请按需修改）
============================================================
SCOPES = ['https://www.googleapis.com/auth/gmail.modify']

触发条件：发件人、收件人
FROM_EMAIL = 'no-reply@acedrive.sg'
TO_EMAIL = 'corporate@acedrive.sg'

回复设置
CC_EMAIL = 'corporate@acedrive.sg' # 抄送地址
LABEL_NAME = '已自动回复' # 防重复标签
REPLY_SUBJECT_PREFIX = 'Re: ' # 回复主题前缀

回复正文模板（可自由修改）
REPLY_BODY = """Dear customer,

Thanks for your enquiry. I will contacted you via WhatsApp shortly. 

Thank you and regards, 
Sylvia
"""

日志配置
LOG_LEVEL = logging.INFO

============================================================
以下为代码实现，一般无需修改
============================================================
logging.basicConfig(
level=LOG_LEVEL,
format='%(asctime)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(name)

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

def get_or_create_label(service, label_name):
"""获取或创建标签"""
results = service.users().labels().list(userId='me').execute()
for label in results.get('labels', []):
if label['name'] == label_name:
return label['id']

body = {
'name': label_name,
'labelListVisibility': 'labelShow',
'messageListVisibility': 'show'
}
label = service.users().labels().create(userId='me', body=body).execute()
logger.info("已创建标签: %s", label_name)
return label['id']

def extract_customer_email(service, msg_id):
"""从原始邮件中提取客户邮箱（优先 reply-to）"""
msg = service.users().messages().get(
userId='me',
id=msg_id,
format='raw'
).execute()

raw_data = base64.urlsafe_b64decode(msg['raw'])
parsed = BytesParser(policy=policy.default).parsebytes(raw_data)

reply_to = parsed.get('reply-to')
if reply_to:
return parseaddr(reply_to)[1]

from_addr = parsed.get('from')
if from_addr:
return parseaddr(from_addr)[1]

return None

def send_reply(service, original_msg_id, to_email, cc_email, body):
"""发送回复邮件（带抄送）"""
msg = MIMEText(body, 'plain', 'utf-8')
msg['To'] = to_email
msg['Cc'] = cc_email
msg['Subject'] = REPLY_SUBJECT_PREFIX + '您的租车咨询'
msg['In-Reply-To'] = original_msg_id
msg['References'] = original_msg_id

raw = base64.urlsafe_b64encode(msg.as_bytes()).decode('utf-8')
result = service.users().messages().send(
userId='me',
body={
'raw': raw,
'threadId': original_msg_id
}
).execute()

logger.info("已回复 %s，抄送 %s", to_email, cc_email)
return result

def main():
"""主函数"""
try:
service = get_gmail_service()
except Exception as e:
logger.error("Gmail 服务初始化失败: %s", e)
return

label_id = get_or_create_label(service, LABEL_NAME)

搜索条件：来自 FROM_EMAIL，发给 TO_EMAIL，未读，且未打标签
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

1. 提取客户邮箱
customer_email = extract_customer_email(service, msg_id)
if not customer_email:
logger.warning("无法提取客户邮箱，跳过 %s", msg_id)
continue

2. 发送回复
send_reply(service, msg_id, customer_email, CC_EMAIL, REPLY_BODY)

3. 标记为已处理（添加标签 + 标记已读）
service.users().messages().modify(
userId='me',
id=msg_id,
body={
'addLabelIds': [label_id],
'removeLabelIds': ['UNREAD']
}
).execute()
logger.info("已标记邮件 %s 为已处理", msg_id)

避免触发速率限制
time.sleep(1)

except HttpError as e:
logger.error("处理邮件 %s 时 API 出错: %s", msg_id, e)
except Exception as e:
logger.error("处理邮件 %s 时发生未知错误: %s", msg_id, e)

except HttpError as e:
logger.error("搜索邮件时 API 出错: %s", e)
except Exception as e:
logger.error("程序执行出错: %s", e)

if name == 'main':
main()

5. 部署说明
5.1 前置准备

在 Google Cloud Console 创建项目

启用 Gmail API

创建 OAuth 2.0 凭证（桌面应用类型）

下载 credentials.json 放到脚本同目录

5.2 安装依赖
pip install google-auth-oauthlib google-api-python-client

5.3 首次运行
python auto_reply.py

执行后会弹出浏览器，使用 sylvia.sun@acedrive.sg 登录授权，授权后生成 token.json，后续自动使用。

5.4 定时运行（每分钟执行一次）

Linux/macOS：使用 cron

cd /path/to/script && /usr/bin/python3 auto_reply.py >> logs.log 2>&1

Windows：使用任务计划程序

云函数：推荐阿里云函数计算 / AWS Lambda / Google Cloud Functions（免运维）

6. 测试要点
用测试邮箱发送模拟邮件，确认能正确提取 reply-to

确认回复邮件的 To 和 Cc 字段正确

确认原邮件被打上标签，不会重复处理

测试错误场景（无网络、API 限流等）

7. 注意事项
脚本使用 Gmail API 的配额限制，建议每分钟最多执行 1 次

生产环境建议使用 Google Workspace 服务账号（Service Account）替代 OAuth 2.0，更稳定

务必在测试环境充分验证后再上线

建议保留日志，便于排查问题