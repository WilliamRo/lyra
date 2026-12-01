// Shared card-validity fixture (Task #67). test_engine.js checks markdown.js parseQuestions and
// test_server.py checks questions.parse_question_spec against the same cases, so the server never
// counts a fence the board renders as code. Python reads the array literal after "QUESTION_SPEC_CASES =".
var QUESTION_SPEC_CASES = [
  {"src": "{oops", "valid": false},
  {"src": "[]", "valid": false},
  {"src": "{}", "valid": false},
  {"src": "{\"questions\": []}", "valid": false},
  {"src": "{\"questions\": \"x\"}", "valid": false},
  {"src": "{\"questions\": [null]}", "valid": false},
  {"src": "{\"questions\": [{\"type\": \"text\"}]}", "valid": false},
  {"src": "{\"questions\": [{\"label\": \"   \"}]}", "valid": false},
  {"src": "{\"questions\": [{\"label\": \"x\", \"type\": \"slider\"}]}", "valid": false},
  {"src": "{\"questions\": [{\"label\": \"x\", \"type\": \"choice\"}]}", "valid": false},
  {"src": "{\"questions\": [{\"label\": \"x\", \"type\": \"choice\", \"options\": [true]}]}", "valid": false},
  {"src": "{\"questions\": [{\"label\": \"x\", \"type\": \"choice\", \"options\": [1e999]}]}", "valid": false},
  {"src": "{\"questions\": [{\"label\": \"x\", \"type\": \"choice\", \"options\": [\"\", \" \"]}]}", "valid": false},
  {"src": "{\"questions\": [{\"label\": \"x\", \"type\": \"choice\", \"allow_other\": \"true\"}]}", "valid": false},
  {"src": "{\"questions\": [{\"label\": \"x\", \"default\": NaN}]}", "valid": false},
  {"src": "{\"questions\": [{\"label\": \"x\", \"default\": true}]}", "valid": false},
  {"src": "{\"questions\": [{\"label\": \"x\", \"default\": {\"a\": 1}}]}", "valid": false},
  {"src": "{\"title\": 3, \"questions\": [{\"label\": \"x\"}]}", "valid": false},
  {"src": "{\"questions\": [{\"label\": \"1\"}, {\"label\": \"2\"}, {\"label\": \"3\"}, {\"label\": \"4\"}, {\"label\": \"5\"}, {\"label\": \"6\"}, {\"label\": \"7\"}, {\"label\": \"8\"}, {\"label\": \"9\"}, {\"label\": \"10\"}, {\"label\": \"11\"}, {\"label\": \"12\"}, {\"label\": \"13\"}]}", "valid": false},
  {"src": "{\"title\": null, \"questions\": [{\"label\": \"Only\", \"type\": null}]}", "valid": true, "title": "", "count": 1, "can_answer": "owner"},
  {"src": "{\"title\": \"  CSP   rollout \", \"questions\": [{\"label\": \"Split?\", \"type\": \"choice\", \"options\": [\"Val\", 2.5, 3]}, {\"label\": \"Notes\"}]}", "valid": true, "title": "CSP rollout", "count": 2, "can_answer": "owner"},
  {"src": "{\"questions\": [{\"label\": \"x\", \"type\": \"multi\", \"options\": [], \"allow_other\": true, \"default\": [\"a\"]}]}", "valid": true, "title": "", "count": 1, "can_answer": "owner"},
  {"src": "{\"title\": \"Open\", \"can_answer\": \"all\", \"questions\": [{\"label\": \"x\", \"default\": 4}]}", "valid": true, "title": "Open", "count": 1, "can_answer": "guests"},
  {"src": "{\"title\": \"Named\", \"can_answer\": [\"@Alice\", \"bob\", \"alice\"], \"questions\": [{\"label\": \"x\"}]}", "valid": true, "title": "Named", "count": 1, "can_answer": ["alice", "bob"]},
  {"src": "{\"title\": \"Bad list\", \"can_answer\": [\"ok\", \"bad handle!\"], \"questions\": [{\"label\": \"x\"}]}", "valid": true, "title": "Bad list", "count": 1, "can_answer": "owner"},
  {"src": "{\"title\": \"Empty list\", \"can_answer\": [], \"questions\": [{\"label\": \"x\"}]}", "valid": true, "title": "Empty list", "count": 1, "can_answer": "owner"}
];
