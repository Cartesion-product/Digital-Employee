"""Shared create/edit form for the operator's model catalog."""

import os
from html import escape

from pydantic import ValidationError

from ..auth.browser import field
from ..catalog import EditModel, NewModel
from ..errors import ApiError
from ..providers import Tuning, origin
from .console import shell

ROOT = "/ops/models"
NUMBERS = {
    "temperature": ("随机性", 0, 2, "0.01"),
    "top_p": ("核采样", 0, 1, "0.01"),
    "top_k": ("候选词数", 1, 10000, 1),
    "max_tokens": ("最大输出 Token", 1, 10000000, 1),
    "presence_penalty": ("出现惩罚", -2, 2, "0.01"),
    "frequency_penalty": ("频率惩罚", -2, 2, "0.01"),
    "seed": ("随机种子", 0, 2147483647, 1),
}
FIELDS = {"provider": "服务商名称", "base_url": "服务地址", "api_key": "API 密钥", "timeout": "超时秒数",
          "code": "平台标识", "label": "展示名称", "upstream_model": "上游模型名", "revision": "版本",
          "enable_thinking": "思考模式", "include_usage": "流式用量", "reasoning_effort": "推理强度",
          **{key: spec[0] for key, spec in NUMBERS.items()}}


def configuration(values, editing):
    tuning = {k: values[k] for k in Tuning.model_fields if values.get(k)}
    try:
        schema = EditModel if editing else NewModel
        return schema.model_validate({**values, "tuning": tuning})
    except ValidationError as exc:
        names = [FIELDS.get(err["loc"][-1], "表单") for err in exc.errors(include_input=False)]
        raise ApiError(422, "invalid_model", "请检查" + "、".join(names) + "。密钥需重新填写。") from None


def editor(actor, csrf, model=None, *, values=None, error=None):
    editing = model is not None
    title = "编辑模型" if editing else "添加模型"
    action = f"{ROOT}/{model.id}/configuration" if editing else ROOT
    settings = {}
    if editing:
        settings = {**model.parameters, "code": model.code, "label": model.label,
                    "provider": model.provider, "base_url": origin(model), "timeout": model.timeout,
                    "upstream_model": model.upstream_model}
    if values:
        settings.update({key: value for key, value in values.items() if key in FIELDS and key != "api_key"})

    def value(key, default=""):
        return escape(str(settings.get(key, default)), quote=True)

    def number(key, spec):
        label, low, high, step = spec
        return (
            f'<label>{label} <small>{key}</small>'
            f'<input name="{key}" value="{value(key)}" type="number" step="{step}" min="{low}" max="{high}" '
            f'placeholder="{low} 至 {high}"></label>'
        )

    def choice(key, options):
        items = '<option value="">不指定</option>'
        for code, label in options:
            selected = " selected" if value(key).lower() == code else ""
            items += f'<option value="{code}"{selected}>{label}</option>'
        return f'<label>{FIELDS[key]} <small>{key}</small><select name="{key}">{items}</select></label>'

    revision = field("revision", "", "hidden", str(model.revision)) if editing else ""
    identifier = (
        f'<input readonly value="{escape(model.code)}">' if editing else
        f'<input required name="code" maxlength="100" value="{value("code")}" placeholder="例如 team-chat">'
    )
    has_key = editing and bool(model.key_ciphertext or (origin(model) and os.getenv("SAAS_MODEL_KEY")))
    hint = "已配置，留空保留现有密钥" if has_key else "填写服务商颁发的密钥"
    if has_key and not model.base_url:
        hint = "沿用服务端默认密钥，填写后改为独立密钥"
    flag = "" if has_key else " required"
    alert = f'<p role="alert">{escape(error.message)}</p>' if error else ""
    params = "".join(number(name, spec) for name, spec in NUMBERS.items())
    switch = [("true", "开启"), ("false", "关闭")]
    params += choice("enable_thinking", switch)
    params += choice("reasoning_effort", [("low", "低"), ("medium", "中"), ("high", "高")])
    params += choice("include_usage", switch)
    state = "保存后，后续请求使用新配置。" if editing else "新模型默认下架，可先试运行再上架。"
    content = (
        f'<a class="back" href="{ROOT}">← 返回模型目录</a>{alert}'
        f'<form class="model-editor" method="post" action="{action}" autocomplete="off">'
        f'{field("csrf", "", "hidden", csrf)}{revision}'
        '<div class="compose"><section><h2><small>01</small>服务连接</h2>'
        '<p class="quiet">使用兼容 OpenAI 的对话接口，密钥仅在服务端加密保存。</p>'
        f'<label>服务商名称<input required name="provider" value="{value("provider")}" maxlength="80" '
        'placeholder="例如 DeepSeek、阿里云百炼或自建服务"></label>'
        f'<label>服务地址（Base URL）<input type="url" required name="base_url" value="{value("base_url")}" '
        'maxlength="512" placeholder="https://api.example.com/v1"></label>'
        '<p class="quiet">填写 HTTPS 根地址，系统自动补全 /chat/completions。请勿在地址中填写密钥。</p>'
        f'<label>API 密钥<input type="password" name="api_key" maxlength="4096" autocomplete="new-password" '
        f'placeholder="{hint}"{flag}></label>'
        '<p class="quiet">更换服务地址时必须重新输入密钥。</p></section>'
        '<section><h2><small>02</small>模型映射</h2>'
        '<p class="quiet">平台标识用于员工权限和助手模板，保存后不可修改。</p>'
        f'<label>平台标识{identifier}</label>'
        f'<label>展示名称<input required name="label" maxlength="100" value="{value("label")}" placeholder="用户看到的模型名称"></label>'
        f'<label>上游模型名<input required name="upstream_model" maxlength="200" value="{value("upstream_model")}" '
        'placeholder="例如 deepseek-chat 或组织名/模型名"></label>'
        f'<label>请求超时（秒）<input type="number" required name="timeout" min="1" max="180" value="{value("timeout",90)}"></label>'
        '</section></div><section><h2><small>03</small>推理参数</h2>'
        '<p class="quiet">留空沿用客户端或服务商默认值。已填写的参数优先使用，最大输出取请求和配置中较小的值。'
        '仅开启服务商支持的选项。</p>'
        f'<div class="parameter-grid">{params}</div></section>'
        f'<div class="editor-end"><span>{state}</span><a class="button" href="{ROOT}">取消</a>'
        '<button type="submit" class="primary">保存配置</button></div></form>'
    )
    return shell(title, content, status=error.status if error else 200, active="models",
                 email=actor.email, description="配置调用地址、身份验证和模型推理参数。")
