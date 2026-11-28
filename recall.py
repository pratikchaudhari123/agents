"""Bounded retrieval over knowledge and earlier conversation messages."""
from difflib import SequenceMatcher
import unicodedata

STOP = set("the is a an and to of it my me what was do can you i in for hai kya aur ka ki ke आहे काय आणि मला".split())


def terms(text):
    normalized = unicodedata.normalize("NFKC", text).casefold()
    return set("".join(
        char if char.isalnum() or unicodedata.category(char).startswith("M") else " "
        for char in normalized
    ).split()) - STOP


def relevant(query, candidates, limit):
    keywords = terms(query)
    ranked = []
    for text, value in candidates:
        words = terms(text)
        score = 3 * len(keywords & words)
        for keyword in keywords - words:
            if len(keyword) >= 4 and any(
                abs(len(keyword) - len(word)) <= 2
                and SequenceMatcher(None, keyword, word, autojunk=False).ratio() >= .8
                for word in words
            ):
                score += 1
        if score:
            ranked.append((score, value))
    return [value for _, value in sorted(ranked, key=lambda pair: -pair[0])[:limit]]
