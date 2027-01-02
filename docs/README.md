# prmap documentation

The [README](../README.md) shows what prmap does and how to start. These pages go further.

- [Installing and commands](commands.md): installing from a clone, private repositories, every command and option.
- [On every pull request](github-action.md): the GitHub Action that comments on each PR, and what it can see.
- [The map page](the-map.md): everything on the page, what each box, line and tag means, and the keys.
- [prmap with AI agents and in reviews](agents-and-reviews.md): the map as text, the MCP server and its
  tools, and the review commands (`checks`, `referee`, `coverage`, `findings`, `description`, `self-check`,
  `split`), each with what it was tried on and what it found.
- [How accurate the lines are](accuracy.md): how calls are matched to definitions, how types are worked out,
  and the three checks of the links on real PRs.
- [Known limits](known-limits.md): what prmap does not read, follow or check.
- [What prmap reads, sends and stores](what-prmap-reads-sends-stores.md): every file, network call and
  cache, command by command.
- [The agent token test](../experiments/agent-tokens/README.md): eight rounds of Claude Code answering the same
  review question with and without prmap, with every answer kept.
- [Working on prmap](development.md): running the tests, checking it against real PRs, and making the demo and video.
