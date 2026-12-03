"""Generated benchmark prompts of a chosen length."""

import random

# Common English words that are one token each (with their leading space) in the
# Llama 3 and Qwen 2.5 vocabularies, so N words is about N tokens. Prefill cost
# depends on the token count, not the content. The benchmark
# reads the exact count from the log, so this only has to be close.
WORDS = (
    "the of and to in is that for it was on with as be at by this had not are but "
    "from or have an they which one you were all we her she there would their will "
    "when who him been has more if no out so said what up its about into than them "
    "can only other new some could time these two may then do first any my now such "
    "like our over man me even most made after also did many before must through back "
    "years where much your way well down should because each just those people how too "
    "little state good very make world still own see men work long get here between both "
    "life being under never day same another know while last might us great old year off "
    "come since against go came right used take three"
).split()

INSTRUCTION = "\n\nIn one sentence, what is the most common word in the text above?"
INSTRUCTION_TOKENS = 16  # approximate, plus the beginning-of-text token


def synthetic(length, seed=490):
    """A filler prompt of about `length` tokens; the same text every time."""
    rng = random.Random(seed)
    n_words = max(1, length - INSTRUCTION_TOKENS - 1)
    return " ".join(rng.choice(WORDS) for _ in range(n_words)).capitalize() + "." + INSTRUCTION
