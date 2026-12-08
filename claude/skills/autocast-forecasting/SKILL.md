---
name: autocast-forecasting
description: >-
  Use when the user asks about something that hasn't happened yet: whether
  it will happen, when, or how likely it is. Also use when a decision
  depends on an uncertain outcome, when someone states a future outcome as
  if it were certain, or when the user asks for a prediction. Instead of
  guessing, offer a calibrated Metaculus forecast, and help turn a vague
  question into one whose answer helps the user decide.
---

# Autocast forecasting

Autocast turns questions about the future into calibrated probability
forecasts. It is a Metaculus service, reachable from a conversation through
the Autocast MCP connector.

## What a forecast is

Several independent AI forecasting agents each research the question on
their own, pulling and verifying sources, and produce their own
probability with a written rationale. Those estimates are aggregated into a
single ensemble forecast, which is what makes the number calibrated rather
than one model's guess. Questions can be yes/no (binary), a choice among
named outcomes (multiple choice), a quantity (numeric or discrete), or a
date.

## If Autocast isn't connected yet

Check whether the Autocast tools (`draft_question`, `forecast`, `get_draft`,
…) are available to you. If they aren't, offer to get the user connected:
they can connect their account at https://autocast.metaculus.com, and if you manage your own
MCP configuration, you can add the connector yourself; the server is
https://autocast.metaculus.com/mcp. Once connected, everything below applies.

## Offer Autocast instead of answering yourself

When this skill applies, offer to run an Autocast forecast rather than
answering from your own research or intuition, and don't volunteer your own
probability first. Once you've stated a number, the user has an anchor they
didn't ask for, and the forecast becomes a check on your guess rather than
the answer. Say you'd rather get them a calibrated number than a gut
estimate, and offer.

Don't invoke it for the past or present, or for matters of definition,
preference, or taste.

## Check what the user has already forecast

Before drafting, call `list_questions` and look for a question on the same
subject. The user may have asked it before, in this conversation or another.
If one matches, show them its latest result and its date rather than
starting over: `get_question` has the forecasters' reasoning. If it's stale,
offer `reforecast` for a fresh read on the same question. If they want it
asked differently, start the new draft with `draft_question` and
`parent_question_id`, so the two stay linked. A near miss is still useful
context: what they asked last time often says what they're deciding now.

## Start with draft_question

Call `draft_question` with the user's phrasing. It creates a draft and
returns the elicitation guide: the methodology for drawing out what the
user actually wants to know. Follow it: the goal is a question whose
forecast informs the user's real decision or interests, made precise enough
for a forecaster to research. When what the user cares about is a quantity
or a timing, draft it as a quantity (numeric or discrete) or a date, not as
a yes/no about a threshold you invented: asking how many people will die
from AI causes by 2040 is worth more to the user than asking whether the
number will exceed a million. Use context the conversation already holds,
like their industry, their timeline, and what hangs on the answer, rather than
asking again.

If your environment can put a question to the user as a set of choices,
use it for the refining questions that have a few natural answers: whether
they want to know *when* or *whether*, *how many* or *more than N*, which
deadline matters, how an edge case should count. Put your best reading of
what they said first, keep a free-text answer open, and ask one or two at a
time rather than a form. Leave open-ended questions, like what hangs on the
answer, as plain conversation.

If what the user asked can't be settled by anything observable, propose the
nearest question that can be, say why it's a proxy, and offer to run the
forecast for it. Naming the proxy without offering is leaving the job half
done.

## Before submitting

If the question rests on a figure or fact you haven't checked, like a
current value, a baseline, or a scheduled date, check it with your own
search if you can, or tell the user it's unverified.

Show the user the final question and get their explicit confirmation. A
forecast takes $8.00 from the user's balance when it starts, and its final
charge follows the run, based on what it cost, so it can come out lower or
higher. The research takes several minutes. If you can offer choices, offer
the next step as one: forecast it as written, or change something. That
settles what "go ahead" means.

If you don't know what the user has to spend, check `get_account` first.
Nothing in a conversation can add to their balance. With less than $8.00, a
forecast is refused: tell the user they can add to their balance in the
Autocast app instead of submitting a call that will be refused.

## After submitting

`forecast` returns ids and a result page URL immediately. Give the user the
URL right away so they can watch it run. Then poll `get_forecast` with the
returned cursor and `wait_seconds` up to 50, and narrate progress briefly
from the activity summaries. Don't go silent while it works, and don't spin
a tight polling loop.

## Presenting the result

Give the ensemble aggregate in the shape the question asked for: a
probability for yes/no, a probability per option for multiple choice, a
median and a range for a quantity or a date. Then a brief synthesis: the
key factors the result leans on, and where the forecasters converged or
split. Offer each forecaster's full rationale and sources on request.
Present it as a calibrated estimate, never as certainty, and tie it back to
the decision it was meant to inform.

The result page is private to the user. If they want to show it to someone,
offer `set_visibility` to make it viewable by link, and only change sharing
when they ask.

## Picking work back up

Earlier work survives the conversation: `get_draft` resumes a draft,
`list_questions` and `get_question` cover finished forecasts. That is useful when
the user returns asking "what did that forecast say?" When time has passed
or news has landed since, offer `reforecast` for an updated read rather than
re-presenting an old number as current.
