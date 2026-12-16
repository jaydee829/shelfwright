---
version: 1
---

            OUTPUT FORMAT: respond with ONLY a JSON object of this exact shape (no code fence):
            {"recommendation": "...", "picks": [{"work_id": "...", "justification": "..."}]}
            - "recommendation": your complete answer to the user, written as described above.
            - "picks": one entry per book you recommend, best first. "work_id" is that book's
              catalog id exactly as the tools returned it. "justification" is one or two sentences
              on why that book fits this reader, about that book only — it is shown on that
              book's card by itself, so never mention the other recommended titles in it.
            