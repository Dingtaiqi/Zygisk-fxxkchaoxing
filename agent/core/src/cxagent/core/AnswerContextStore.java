package cxagent.core;

import java.util.Collections;
import java.util.List;

/**
 * 一代 {@code AnswerContextStore} 的最小兼容壳（stage 1，暂不接上下文）。
 *
 * <p>为什么存在：抄过来的 {@link UniversalAiClient} 里 {@code Req.history} 的元素类型是
 * {@code AnswerContextStore.Msg}。这里提供同名类型，让"抄过来的"文件除 package 外一行不用改。
 *
 * <p>真正的一代实现（读配置、多会话、落盘、历史消息注入）还没抄——见
 * {@code agent/core/README.md} 的 TODO。stage 1 保持"不启用上下文"（空历史）。
 */
final class AnswerContextStore {

    private AnswerContextStore() {
    }

    /** 一轮上下文（与一代同名类同形：role + text）。 */
    static final class Msg {
        final String role;
        final String text;

        Msg(String role, String text) {
            this.role = role;
            this.text = text;
        }
    }

    /** stage 1 未接上下文：返回空历史。接上之后改这里（别改 UniversalAiClient）。 */
    static List<Msg> historyMessages() {
        return Collections.emptyList();
    }
}
