# Watching reviewers use the map

Five sessions, about 15 minutes each, with people who review pull requests and did not build prmap. The
goal is to see what they do with the page, not to hear whether they like it: people answer "would you use
this?" kindly, and the answer predicts little. If two or three of the five react the same strong way,
that is the signal; more sessions add less than fixing what the five showed and testing again.

**Who interviews:** someone other than me if possible, with me watching and taking notes. The builder
leads, defends and explains without meaning to.

## Before

- Pick a real PR the person would review anyway, ideally one that changes a signature or removes a
  method. `demand/flask-5918.html` is a stand-in if they have none.
- Make the map: `prmap <PR link> -o review.html`. Open it in a browser, side panel visible, and the PR's
  GitHub page in another tab.

## The session

1. **Welcome (1 min).** "We're testing the tool, not you. There are no wrong moves. Please think aloud."
2. **Context (2 min).** "Tell me about the last PR you reviewed. What did you look at first? What were
   you worried about?"
3. **Introduce (30 s).** "This page is made from that PR. Use it if it helps, ignore it if it doesn't."
4. **Task (8 min).** "Review this PR the way you normally would." Then stay quiet. If they stop talking:
   "What are you thinking?" If they ask how something works: "What would you expect it to do?"
5. **Debrief (3 min).** Open questions only, no yes/no:
   - "What did you look at first on the page, and why?"
   - "What did you look for and not find?"
   - "Was there anything on the page you didn't trust?"
   - "What would you comment on this PR?" (compare with what the page showed)

## What to write down

| | Notes |
|---|---|
| Where their eyes went first (map, side panel, "Worth a look", a box) | |
| Did they find and use Components, List, search, "Show only its neighbours"? | |
| Anything misread: a dashed line taken as certain, a box thought changed | |
| A caller or break they found through the page that the diff alone would not show | |
| When they went back to the plain diff, and what sent them there | |
| What they looked for and could not find | |
| Whether they mentioned the page in their review comments without being asked | |

## After the five

Write, in two sentences each: what the page did for them, and the one thing that most got in the way.
Count how many of the five had the same strong reaction. Fix the worst problem, then test again.
