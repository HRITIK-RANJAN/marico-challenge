"""A scripted stand-in for Claude, so the agent loop can be tested without an API key.

    llm = ScriptedLLM([
        reply("Namaste! Kya main Friends Provisions se baat kar rahi hoon?"),
        reply("Ji, shukriya.", tool("verify_identity", is_correct_party=True, owner_name="")),
        reply("Order likh liya."),
    ])
Each `reply(...)` is one model response; a reply with tools makes the agent run them and ask again.
"""
import itertools

from app.llm import LLMReply, ToolCall

_ids = itertools.count(1)


def tool(name: str, **args) -> ToolCall:
    return ToolCall(id=f"toolu_{next(_ids)}", name=name, input=args)


def reply(text: str = "", *tools: ToolCall) -> LLMReply:
    content = ([{"type": "text", "text": text}] if text else []) + [
        {"type": "tool_use", "id": t.id, "name": t.name, "input": t.input} for t in tools]
    return LLMReply(content=content, text=text, tool_calls=list(tools), stop_reason="tool_use" if tools else "end_turn")


class ScriptedLLM:
    def __init__(self, replies: list[LLMReply]):
        self.replies = list(replies)
        self.requests: list[dict] = []  # what the agent sent, for assertions

    def complete(self, system, messages, tools) -> LLMReply:
        self.requests.append({"system": system, "messages": list(messages), "tools": tools})
        if not self.replies:
            raise AssertionError("ScriptedLLM ran out of replies")
        return self.replies.pop(0)
