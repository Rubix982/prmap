# Watching one reviewer use the map

Fifteen minutes with someone who reviews pull requests and did not build prmap. The goal is to see where
the page helps and where it misleads, before deciding anything about the product.

## Before

- Pick one real PR they would review anyway, ideally one that changes a signature or removes a method.
  `demand/flask-5918.html` is a usable stand-in if they don't have one (109 outside callers).
- Make the map: `prmap <PR link> -o review.html`. Have it open in a browser, side panel visible.
- Have the PR's GitHub page open in another tab.

## During (say very little)

1. "Review this PR the way you normally would. Use this page if it helps; ignore it if it doesn't." (8 min)
2. Then: "What would you comment on this PR?" (2 min)
3. Then three questions, in this order:
   - "What did you look at first on the page?"
   - "Was there anything on the page you didn't trust, or didn't understand?"
   - "What did you look for and not find?"

## What to write down

| | Notes |
|---|---|
| Where their eyes went first (map, side panel, "Worth a look", a specific box) | |
| Did they open the Components or List view? Did they find the search? | |
| Anything they misread: a dashed line taken as certain, a box they thought was changed | |
| A caller or break they found through the page that the diff alone would not show | |
| Time until they went back to the plain diff, if they did | |
| What they looked for and could not find | |
| Would they use it on their next PR? (ask last) | |

## After

Write two sentences: what the page did for them, and the one thing that most got in the way. One session
is an anecdote; three that agree are a direction.
