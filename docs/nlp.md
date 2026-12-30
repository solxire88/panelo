# Free-text analysis: not built

The brief plans nightly language detection, sentiment and theme classification (section 6, P4). It is not
built. Comments are only stored redacted in `core.fact_answer_text`, and no mart or dashboard shows any comment.

Why, and what is needed to build it:

1. **Model licences (open question 11.3.2), checked 2026-12-26 through web search only.**
   - Embeddings: [`intfloat/multilingual-e5-small`](https://huggingface.co/intfloat/multilingual-e5-small) is
     tagged MIT on its model page.
   - Sentiment: for
     [`cardiffnlp/twitter-xlm-roberta-base-sentiment`](https://huggingface.co/cardiffnlp/twitter-xlm-roberta-base-sentiment)
     no licence was found, and its repository refers to the terms of the datasets and of Twitter. Do not use it
     for a client until the licence is confirmed, or choose a model with an explicit one.
2. **A labelled set.** 200 comments labelled by hand, to check macro-F1 >= 0.70 and sentiment accuracy >= 0.80.
3. **A decision** on the sentiment model, by the project owner.
