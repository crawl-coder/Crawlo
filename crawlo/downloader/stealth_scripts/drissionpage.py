#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
DrissionPage 反检测脚本

DrissionPage 使用真实 Chrome 浏览器，自动化特征较少，
但仍需隐藏 webdriver 标识以绕过基础反爬检测。
"""

from .navigator import NAVIGATOR_STEALTH_SCRIPT

# 基础反检测脚本与 Playwright 共用同一份源（navigator.NAVIGATOR_STEALTH_SCRIPT）。
# 两者此前仅注释标题与 console.log 文本不同；常量名保留为别名以兼容既有导入。
DRISSIONPAGE_STEALTH_SCRIPT = NAVIGATOR_STEALTH_SCRIPT

DRISSIONPAGE_ADVANCED_SCRIPT = """
// ========== DrissionPage 高级反检测脚本 ==========

// Canvas 指纹噪声
const originalToDataURL = HTMLCanvasElement.prototype.toDataURL;
HTMLCanvasElement.prototype.toDataURL = function(type) {
    const context = this.getContext('2d');
    if (context) {
        try {
            const imageData = context.getImageData(0, 0, this.width, this.height);
            const data = imageData.data;
            for (let i = 0; i < data.length; i += 4) {
                if (Math.random() < 0.005) {
                    data[i] = Math.max(0, Math.min(255, data[i] + Math.floor(Math.random() * 2)));
                    data[i + 1] = Math.max(0, Math.min(255, data[i + 1] + Math.floor(Math.random() * 2)));
                    data[i + 2] = Math.max(0, Math.min(255, data[i + 2] + Math.floor(Math.random() * 2)));
                }
            }
            context.putImageData(imageData, 0, 0);
        } catch (e) {}
    }
    return originalToDataURL.apply(this, arguments);
};

// WebGL 指纹伪造
if (window.WebGLRenderingContext) {
    const getParameterProxyHandler = {
        apply: function(target, thisArg, args) {
            const param = args[0];
            if (param === 37445) return 'Google Inc. (NVIDIA)';
            if (param === 37446) return 'ANGLE (NVIDIA, NVIDIA GeForce GTX 1080 Direct3D11 vs_5_0 ps_5_0, D3D11)';
            return target.apply(thisArg, args);
        }
    };
    
    const originalGetParameter = WebGLRenderingContext.prototype.getParameter;
    WebGLRenderingContext.prototype.getParameter = new Proxy(originalGetParameter, getParameterProxyHandler);
}

// AudioContext 指纹噪声
if (window.AudioContext || window.webkitAudioContext) {
    const OriginalAudioContext = window.AudioContext || window.webkitAudioContext;
    const proxyAudioContext = new Proxy(OriginalAudioContext, {
        construct(target, args) {
            const ctx = new target(...args);
            const originalCreateOscillator = ctx.createOscillator.bind(ctx);
            ctx.createOscillator = function() {
                const oscillator = originalCreateOscillator();
                const originalFrequency = oscillator.frequency;
                Object.defineProperty(oscillator, 'frequency', {
                    get() {
                        return {
                            value: originalFrequency.value + (Math.random() * 0.0001 - 0.00005),
                            setValueAtTime: originalFrequency.setValueAtTime.bind(originalFrequency)
                        };
                    }
                });
                return oscillator;
            };
            return ctx;
        }
    });
    window.AudioContext = proxyAudioContext;
    if (window.webkitAudioContext) {
        window.webkitAudioContext = proxyAudioContext;
    }
}
"""


def get_drissionpage_stealth_script(level: str = 'basic') -> str:
    """
    根据反检测级别获取 DrissionPage 脚本组合

    Args:
        level: 'none' | 'basic' | 'advanced'

    Returns:
        组合后的脚本字符串
    """
    if level == 'none':
        return ''

    scripts = [DRISSIONPAGE_STEALTH_SCRIPT]

    if level == 'advanced':
        scripts.append(DRISSIONPAGE_ADVANCED_SCRIPT)

    return '\n\n'.join(scripts)
