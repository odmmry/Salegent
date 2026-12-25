// 本地 Pi 的行为实验。模型与订单工具均为内存替身，不访问商城或模型服务。
import assert from "node:assert/strict";
import { createAssistantMessageEventStream } from "@earendil-works/pi-ai";
import { Type } from "typebox";
import { Agent } from "./src/agent.ts";

const model = { id: "mock", name: "mock", api: "openai-responses", provider: "openai",
  baseUrl: "https://example.invalid", input: ["text"], reasoning: false,
  contextWindow: 8192, maxTokens: 2048, cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0 } };

// 固定第一轮输出，排除模型选择差异。第二轮只观察它能看到的消息。
async function simulate(policy) {
  const trace = [];
  let attempts = 0, turns = 0;
  const calls = ["check_order", "apply_refund"].map((name, i) => ({
    type: "toolCall", name, id: "call-" + i, arguments: { order: "demo" },
  }));
  const tools = calls.map(({name}) => ({
    name, label: name, description: name, parameters: Type.Object({order: Type.String()}),
    async execute() {
      if (name === "check_order") {
        trace.push("查单中收到插话");
        agent.steer({role:"user", content:"先别退", timestamp:Date.now()});
      } else {
        attempts++;
        trace.push("调用模拟申请");
      }
      return {content: [{type:"text", text:"ok"}], details:{}};
    },
  }));
  const agent = new Agent({
    initialState: {model, tools:policy === "omit" ? tools.slice(0,1) : tools},
    toolExecution: "sequential",
    beforeToolCall({toolCall}) {
      if (policy === "block" && toolCall.name === "apply_refund") {
        trace.push("拦截未确认申请");
        return {block:true, reason:"缺少独立确认"};
      }
    },
    streamFn(_, context) {
      turns++;
      const first = turns === 1;
      if (!first) {
        assert.ok(context.messages.some(m => m.role === "user" && m.content === "先别退"));
        trace.push("模型看到插话");
      }
      const stream = createAssistantMessageEventStream();
      const stopReason = first ? "toolUse" : "stop";
      const message = {role:"assistant", provider:model.provider, api:model.api, model:model.id,
        content:first ? calls : [{type:"text",text:"end"}], timestamp:Date.now(), stopReason,
        usage:{input:0,output:0,cacheRead:0,cacheWrite:0,totalTokens:0,cost:{...model.cost,total:0}}};
      queueMicrotask(() => stream.push({type:"done",reason:stopReason,message}));
      return stream;
    },
  });
  agent.subscribe(e => {
    if (e.type === "tool_execution_end" && e.toolName === "apply_refund" && e.isError)
      trace.push("申请调用失败");
  });
  await agent.prompt("查一下订单，帮我申请退款");
  assert.equal(agent.state.errorMessage, undefined);
  assert.equal(turns, 2);
  assert.equal(attempts, policy === "allow" ? 1 : 0);
  assert.equal(trace.at(-1),"模型看到插话");
  if (policy !== "allow") assert.ok(trace.includes("申请调用失败"));
  console.log(policy, trace.join(" → "), "模拟申请次数", attempts);
}
for (const policy of ["allow","block","omit"]) await simulate(policy);
