def build_answer_messages(system: str, history: list, rag: str, observations: str, user: str,
                          prior_context: str = "", summary: str = "", facts: str = "",
                          feedback: str = "", web: str = "") -> list:
    """Build a messages list for the model's native chat template
    (create_chat_completion). This replaces the flat User:/Assistant: string
    format the models were never trained on. history is a list of prior turns
    as {'role': 'user'|'assistant', 'content': str}; rag/observations are folded
    into the system message as context so they do not pollute the turn roles.
    prior_context is web content fetched on a recent earlier turn (already
    trimmed by the caller); it is only used when there are no fresh
    observations, so a follow-up about the same page can be answered from it.
    summary is the rolling summary of older turns that no longer fit; facts
    are '- key: value' lines the user stated earlier (pinned, never trimmed
    before the web text). feedback is the user's past corrections/ratings on
    similar questions (FeedbackStore.prompt_block); it goes last, so the
    context fitter trims it first. web is the web capability for a turn with
    no fresh observations: "on" (web access on, this message needed no
    search), "off" (master switch off), or "" (unknown, before consent, or
    the lookup failed), so the model states its capability truthfully.
    """
    style = (
        "You are answering a person in a chat. Reply with a single, direct answer "
        "in plain, natural English prose. Do NOT output JSON, key/value pairs, code "
        "blocks, curly braces, or field names. Do NOT write \"Observation\", "
        "\"Action\", \"Note\", stage directions in parentheses, or any further "
        "turns of dialogue. Write the answer and then stop."
    )
    sys_content = (f"{system}\n\n{style} Use the conversation so far: refer back to "
                   f"earlier details, do not re-ask what the user already told you, and "
                   f"keep helping with their current goal.")
    if facts:
        sys_content += ("\n\nFacts the user told you earlier (if a newer message "
                        "says otherwise, the newer message wins):\n" + facts)
    if summary:
        sys_content += "\n\nConversation so far:\n" + summary
    if rag:
        sys_content += "\n\nKnowledge context:\n" + rag
    if observations:
        # LLM guidance (stays in the system block; NOT moved into the user turn).
        # At answer time the model had "forgotten" it has web tools and would
        # disclaim ("I can't view a page") even after a successful fetch. Mirror
        # the router's existing "the tools are your web access" line here so the
        # model knows this content is real and answers from it. Deliberately does
        # NOT tell it to treat results as authoritative/current -- it just says
        # "you fetched this, use what's relevant", leaving the judgment to the LLM.
        sys_content += ("\n\nYou have live web tools and just used them to fetch "
                        "the content below, so you are not answering from memory "
                        "here: do not say you cannot access the internet, browse, "
                        "or view a page -- you already retrieved this. Read it and "
                        "answer the user's question using whatever in it is "
                        "relevant. Do not write URLs or a list of sources "
                        "yourself: the program adds the sources it read below "
                        "your answer.\n" + observations)
    elif prior_context:
        sys_content += ("\n\nWeb content you fetched earlier in this "
                        "conversation. If the user's message refers back to it, "
                        "answer from it; otherwise ignore it:\n" + prior_context)
    if not observations and web == "on":
        # Web is on and the decision call judged this message needs no search.
        # Without this the model claimed it was offline ("I'm not connected to
        # the internet") when asked whether it can get online.
        sys_content += ("\n\nWeb access is on: you can look things up, and the "
                        "program searches the web when a message needs it, but no "
                        "search was run for this message and none runs during this "
                        "reply. Never say you are offline, and never say you are "
                        "searching, will search now, or have looked it up or "
                        "checked online. If the user asks whether "
                        "you can get online, or wants something looked up but it "
                        "is unclear what, say you can and ask what they would like "
                        "you to look up. If the question needs current information "
                        "(scores, prices, opening hours, news), say plainly that you "
                        "have not looked it up and offer to, and do not state such "
                        "facts from memory. No online sources were given to you, so "
                        "never say or imply you read any (\"according to online "
                        "sources\"), and never name or cite a website, source or "
                        "URL" + (" you did not read above" if prior_context else "")
                        + " as where your answer came from.")
    elif not observations and web == "off":
        sys_content += ("\n\nWeb access is off, so you cannot look anything up"
                        + (" beyond the earlier web content above" if prior_context else "")
                        + ". For anything that changes over time (prices, news, "
                        "scores, weather, software versions, who currently holds "
                        "a role), say you cannot check live information because "
                        "web access is off, and that the user can turn it on in "
                        "the Web Access panel, instead of giving a figure or date. "
                        "If asked whether you can get online, say web access is off "
                        "and that it can be turned on in the Web Access panel. "
                        "Never name or cite a website, source or URL"
                        + (" you did not read above" if prior_context else "")
                        + " as where your answer came from.")
    elif not observations:
        # No live web content this turn (web off, not needed, before consent,
        # or the lookup failed), even when earlier web content is above. Small
        # models otherwise invent current figures and cite sites they never
        # read ("about $150,000 according to CoinMarketCap").
        sys_content += ("\n\nYou have no live web results for this message"
                        + (" apart from the earlier web content above" if prior_context else "")
                        + ". For anything that changes over time (prices, news, "
                        "scores, weather, software versions, who currently holds "
                        "a role), say you cannot check live information right now "
                        "instead of giving a figure or date, and never name or "
                        "cite a website, source or URL"
                        + (" you did not read above" if prior_context else "")
                        + " as where your answer came from.")
    if feedback:
        sys_content += "\n\n" + feedback
    messages = [{"role": "system", "content": sys_content}]
    # Prior conversation turns, if any, so the template frames real multi-turn.
    for turn in (history or []):
        role = turn.get("role")
        content = turn.get("content", "")
        if role in ("user", "assistant") and content:
            messages.append({"role": role, "content": content})
    messages.append({"role": "user", "content": user})
    return messages
