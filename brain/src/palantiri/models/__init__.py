"""Model access for Palantiri.

The catalog (``palantiri.models.catalog``) lists the providers Palantiri
offers: cloud APIs (Anthropic, OpenAI, Google Gemini, OpenRouter, DeepSeek,
Vercel AI Gateway), cloud resources (Azure OpenAI, Microsoft Foundry, AWS
Bedrock), agent tools (Claude Code, Codex, Pi) and extras (Gemini Computer
Use, the offline demo). ``palantiri.models.planner`` wraps the adapters in
the contract the brain needs: messages plus screen frames in, a stream of
plain text out.
"""
