// Shared HTTP delivery, owner composer and rendered DOM expectations for Task 129.
var MENTION_ROUTING_CASES = [
  {
    "name": "parent list item resumes after a nested item",
    "body": "- `open\n  - nested note\n close @reader`",
    "code": ["open close @reader"],
    "highlights": [],
    "composer": ["reader"],
    "deliveries": ["reader"],
    "known_divergence": "The renderer rejoins the parent item. The routing scanner treats the nested item as a boundary and delivers to the reader mentioned inside code."
  },
  {
    "name": "backtick in a link label",
    "body": "[A ` character](https://example.org) and `@reader`",
    "code": ["@reader"],
    "highlights": [],
    "composer": ["writer"],
    "deliveries": []
  },
  {
    "name": "one-line display math separates paragraphs",
    "body": "Example `\n$$x$$\n@reader`",
    "code": [],
    "highlights": ["reader"],
    "composer": ["reader"],
    "deliveries": ["reader"]
  },
  {
    "name": "multiline display math separates paragraphs",
    "body": "Example `\n$$\nx+1\n$$\n@reader`",
    "code": [],
    "highlights": ["reader"],
    "composer": ["reader"],
    "deliveries": ["reader"]
  },
  {
    "name": "unclosed math stays in its paragraph",
    "body": "Example `\n$$x\n@reader`",
    "code": [" $$x @reader"],
    "highlights": [],
    "composer": ["writer"],
    "deliveries": []
  },
  {
    "name": "escaped link opener stays literal",
    "body": "\\[A ` character](https://example.org) and `@reader`",
    "code": ["character](https://example.org) and"],
    "highlights": ["reader"],
    "composer": ["reader"],
    "deliveries": ["reader"]
  },
  {
    "name": "a code span can consume the start of a link",
    "body": "`[A ` character](https://example.org) and `@reader`",
    "code": ["[A ", "@reader"],
    "highlights": [],
    "composer": ["writer"],
    "deliveries": []
  },
  {
    "name": "blank line separates paragraphs",
    "body": "Intro `\n\n@reader`",
    "code": [],
    "highlights": ["reader"],
    "composer": ["reader"],
    "deliveries": ["reader"]
  },
  {
    "name": "heading separates paragraphs",
    "body": "Intro `\n## Heading\n@reader`",
    "code": [],
    "highlights": ["reader"],
    "composer": ["reader"],
    "deliveries": ["reader"]
  },
  {
    "name": "list item separates paragraphs",
    "body": "Intro `\n- item\n@reader`",
    "code": [],
    "highlights": ["reader"],
    "composer": ["reader"],
    "deliveries": ["reader"]
  },
  {
    "name": "fence separates paragraphs",
    "body": "Intro `\n```\nexample\n```\n@reader`",
    "code": [],
    "highlights": ["reader"],
    "composer": ["reader"],
    "deliveries": ["reader"]
  },
  {
    "name": "quote separates paragraphs",
    "body": "Intro `\n> quote\n@reader`",
    "code": [],
    "highlights": ["reader"],
    "composer": ["reader"],
    "deliveries": ["reader"]
  }
];
