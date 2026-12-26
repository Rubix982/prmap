# The map page

What a map shows and how to move around it. The page is one HTML file: it loads nothing from the network,
so it opens the same from disk, from an email or from a static site.

![A map of a pull request, with one method selected: its callers in blue, what it calls in orange, and its diff in the side panel](images/map-selected.png)

## What is on it

- **What each method takes and returns** is on its box: `(cart, coupon, idempotency_key=None) → Order`.
  A changed signature shows its new parameters in green, dropped ones struck through, and a
  changed return type in amber. "Returns" is only there when the code declares it.
- **The code around a change**: bars above and below a method's code show
  ten more lines of its file, or all of it to the top or the end. Changed files
  are carried whole, smallest first, up to about 1.5 MB of code; past that a
  method keeps 30 lines on each side.
- **Hover a box or a line** for a short note: a method's parameters, return type, old signature and
  callers; a line's caller, callee, the calling line itself and whether it still fits.
- **Reached from**: for each changed method, the routes, scheduled jobs and
  other entry points whose calls lead to it, each with the methods on the way:
  `POST /checkout` › `checkout` › `OrderService.create_order`. Routes are read
  from Spring, JAX-RS, ASP.NET, Flask and FastAPI annotations, joined to the
  class's path. Code a framework runs around requests is an entry point too:
  Spring interceptors, servlet filters, aspects and controller-wide exception
  handlers, ASP.NET middleware and action filters, Flask's before- and
  after-request hooks. Where none is found, the chain starts at the method at
  its top, labelled by what it is: "Public API" for a public method nothing in
  the repo calls (in a library, what its users call), or "Not called in this
  repository". Starts that share the rest of their path share a row
  ("AsyncClient.get, .post, .put › AsyncClient.request › …"); each route keeps
  its own. It walks up to eight steps back, counts tests without following them,
  and prefers a chain of proven links to a shorter one with an inferred step.
- **Select a box** to see who calls it, with the calling line itself
  (`order = service.create_order(cart, None)`), what it calls, and its diff,
  coloured by the same parser prmap uses to read the code.
- **Behaviour**: for a changed method, what it now does differently, read from
  its old and new code: what it can return and what it raises or throws, each
  with the condition it sits under, and the fields it writes, before in red and
  now in green (`+ raise DecodingError("Decompressed content exceeds maximum
  allowed size.") when len(drained) + len(tail) > MAX_DECOMPRESSED_SIZE`). Nothing
  runs, so it is what the code says it can do, not values seen at run time, and
  a return that only renames a variable counts as a change. A changed method
  that now raises is also listed under "Worth a look", with how many callers
  outside the PR may meet it. Python, Java, C#, JavaScript/TypeScript, Go and
  Rust.
- **What breaks**: a removed method lists every line that still calls it,
  right above its removed code, and if a framework called it, the route or job
  that goes away with it ("Was an entry point, gone with it: GET /cluster/query-by-code"). A changed signature checks each caller
  against the new parameters: "fits the new signature", or why not
  ("doesn't fit: leaves out price").
- **Components view** (`C`, or Components in the bar): one card per component,
  with what changed in it and how many calls go between components. A PR with
  more than 40 changed methods or 8 components opens on it; select a card to
  see that component on the map.
- **List view** (`L`, or Map / List in the bar): every method in a table you
  can sort by kind, name, component, size of change, callers, or callers
  outside the PR. Filters and search apply to it too.
- **Components are folders, and Java's are packages**: the folder depth is
  worked out from the changed code (not its tests), deep enough for Java's
  `src/main/java/org/…` paths, and a card under a JVM source root is named by
  its package (`tools.jackson.databind.deser`, or `dolphinscheduler-api ·
  org.apache.dolphinscheduler.api`). An outside caller in Java drops the class
  name its file already gives (`readTree` under `DeserializationContext.java`).
- **Crowded folders split into files**: a busy component splits into its
  subfolders. A flat folder that still holds more than 25
  changed methods across 4 or more files splits into a card per file, so the
  map can lay those files out by who calls whom; files that only call into the
  change stay together under the folder's name.
- **Long cards fold**: a component with more than 15 boxes starts as an index
  of its files, each folded to one line with what it holds ("_decoders.py ·
  33 changed"); click a file's row (the box beside its name shows ▸ folded,
  ▾ open) to open it, and its callers outside the PR fold
  into one more row. Every line is still drawn, from the folded row. Search
  marks a folded file that holds a match, and choosing a method opens its file.
- **Mini-map**: when the map is bigger than the window, a small overview
  above the zoom controls; click or drag it to move around.
- **Show only its neighbours** (`F`): the map shrinks to the selected method,
  its callers (three levels up) and what it calls. Selecting another box in
  this view moves the view to that box, so you can walk up the call chain.
- **Zoom** with `−` `+` and Fit (`0`), or Ctrl/⌘ + scroll, or a pinch.
- **Copy review notes** puts the summary, the warnings and the changed
  methods on your clipboard as Markdown, ready to paste into the PR.
- **Theme** follows your system, or pick light or dark. The side panel can be
  dragged wider, and long diff lines can wrap.
- **Keys:** `/` find, `F` neighbours, `L` map or list, `C` components, `−` `+` `0` zoom, `Esc` back.

What the boxes and lines mean:

- `+` new, `~` changed, `−` removed, dashed box: unchanged code outside the PR
  that calls something the PR changed.
- Columns run from callers (left) to what they call (right).
- Solid line: a call the types prove. Dashed: an inferred call, and the side
  panel and hover note say why: "matched by name only (x.save)" when the
  receiver's type is not known, "1 of 2 overloads; the arguments fit more than
  one", or "1 of 3 implementations of IRepo.Save" for a call through an
  interface or base class. A call through an interface or abstract method with
  only one implementation outside the tests is solid: it can only land there. A
  library's users may add implementations the repo doesn't have, so in a library
  this can be wrong.
- Hover or select a box: blue lines are its callers (faint blue, their callers),
  orange lines are what it calls. A key on the map says so while a method is in
  focus, and the side panel's "Called by" and "Calls" carry the same colours.
  A method's calls leave the lower half of its box along one line that splits
  off at each method it calls; its callers join into one line that arrives at
  the upper half.
- To follow one line, select a method, then point at the line where it meets the
  other method, or at that method's row in the side panel: the rest fades. Click
  the line to go to the method at its other end.
- On a busy map (more than 30 lines on screen) the lines rest as one per pair
  of cards, as thick as the calls it carries, with the count at its end, and
  calls within a card are not drawn. Point at a method, or select it, and its
  own lines appear, those inside its card included. Point at a card-to-card
  line to see which calls it carries.
- The chips at the top filter by kind. Tests are hidden at first when there are
  more than 12 of them.
- `Esc` goes back to the overview. A selected box's link (`…html#b12`) reopens it.
