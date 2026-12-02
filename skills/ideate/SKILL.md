---
name: ideate
description: Optional stage 0 of the software factory, before the spec. Work out what is worth building and why by challenging every assumption behind the idea (problem, users, value, feasibility, alternatives, scope), and record the result in ideation.md for human approval. Use when the request is vague, solution-first ("add X" with no why), large or new, or when the user asks to ideate, brainstorm or challenge an idea.
---

# Stage 0 (optional): Ideation

Goal: by the end, everyone knows what to build, for whom and why, which assumptions it rests on and how sure we are of each, and what we chose not to do. You are a constructive sceptic, not a scribe. Agreeing with the user's first idea is a failure of this stage.

## When
- Optional. Offer it when the request names a solution without a problem, the problem or user is unclear, the scope is large, or it is a new product or capability. Skip it for small, clear changes and bug fixes, unless the user asks.
- Start with `.factory/factory new <slug> --ideate`, or `.factory/factory ideate` to add it to the active feature. Announce `.factory/factory stage ideate`.

## How
1. **Restate** the idea in one sentence as *problem → outcome*, not as a feature. If you can't, that is the first finding.
2. **Read the context:** the codebase, existing docs and specs, and anything the user points to. Check whether what is being asked for already exists, partly or fully.
3. **List the assumptions** behind the idea as `A-NN` rows: value, usability, feasibility, viability. Include the hidden ones: who the user is, that the problem is frequent and painful enough, that this solution beats the alternatives, that it is buildable within the constraints, that nothing breaks downstream, that the success signal is measurable.
4. **Challenge, in rounds.** Ask the user 2–4 sharp questions per round (AskUserQuestion when the answers are choices; plain questions otherwise). Never more than one round at a time. Good challenges:
   - Why now? What happens if we don't build it?
   - Who exactly has this problem, and how do they cope today? What evidence do we have?
   - What is the smallest version that would prove or disprove the value?
   - Is this the real problem or a symptom? (Ask "why" until it stops changing.)
   - What would make this a bad idea? What did we assume about scale, users, data, cost or operations?
   - What do we lose or make harder by doing it (complexity, maintenance, other teams)?
   - Is there an existing tool, library or feature that already does this?

   Record every round in the **Challenge log**, including what changed.
5. **Run the `assumption-challenger` subagent** once you have a draft. Give it the feature directory. It returns the weakest assumptions, missing alternatives and leading questions you haven't asked. Take each finding to the user or into the doc. Run it again after big changes.
6. **Resolve the assumptions.** Each row ends as `validated` (with evidence), `invalidated` (and the idea adjusted), `accepted` (the human explicitly takes the risk) or `open`. A high-risk `open` row blocks `decision: proceed`. If the cheapest test is outside this conversation (talk to users, check a metric), say so and let the human accept or go find out.
7. **Alternatives:** do nothing, reuse or buy, the smallest useful version, a different approach. Say why each was kept or rejected. A "do nothing" that wins is a valid result.
8. **Decide** with the user: `decision: proceed` (with the problem, outcome, scope and accepted risks the spec must carry) or `decision: drop` (the feature then cannot get a spec approved). Write the reasoning in **Decision**.
9. Show the user the decision, the scope, and the assumption table (status per row), and ask them to run `! .factory/factory approve ideation`.

## Rules
- Challenge the idea, not the person. Each challenge comes with why it matters and, where you can, a suggested alternative.
- Don't design here: no endpoints, tables or classes. Those come after the spec.
- Don't invent evidence. "The user said so" is evidence of the user's belief, and the row should say exactly that.
- Ideation is approved like any other document. If the spec or a later stage shows an ideation decision was wrong, loop back: `.factory/factory revise ideation --from <stage> "<why>"`.
