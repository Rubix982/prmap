# prmap documentation

The [README](../README.md) covers installing prmap, its commands and what each part does. These pages go
further.

- [The map page](the-map.md): everything on the page, what each box, line and tag means, and the keys.
- [prmap with AI agents and in reviews](agents-and-reviews.md): the map as text, the MCP server and its
  tools, and the review commands (`checks`, `referee`, `coverage`, `findings`, `description`, `self-check`,
  `split`), each with what it was tried on and what it found.
- [How accurate the lines are](accuracy.md): how calls are matched to definitions, how types are worked out,
  and the three checks of the links on real PRs.
- [What prmap reads, sends and stores](what-prmap-reads-sends-stores.md): every file, network call and
  cache, command by command.
- [The agent token test](../experiments/agent-tokens/README.md): eight rounds of Claude Code answering the same
  review question with and without prmap, with every answer kept.

Notes on the project itself:

- [Who prmap is for](who-is-it-for.md), and the two-week test of whether reviewers use it.
- [Testing demand by hand](demand-test.md): the maps of open PRs and the replies drafted for their reviewers.
- [Watching a reviewer use it](reviewer-session.md) and [the review log](review-log.md).
