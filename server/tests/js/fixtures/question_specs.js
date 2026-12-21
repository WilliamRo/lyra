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

var QUESTION_REPLY_CASES = [
  {"title":"Release","body":"Thanks, let me check.","state":null,"note":null},
  {"title":"Release","body":"**Answers: Release**\n- **Which branch?** main","state":"answered","note":null},
  {"title":"Release","body":"@asker **Deferred: release:**\r\n  Need sign-off.\r\nPlease name the reviewer.  ","state":"deferred","note":"Need sign-off.\nPlease name the reviewer."},
  {"title":"Design","body":"**Deferred: Release**\nNeed sign-off.","state":null,"note":null},
  {"title":"Release","body":"**Deferred: Release**\n \t","state":null,"note":null},
  {"title":"Release","body":"**Deferred: Release** Missing date","state":null,"note":null},
  {"title":"Release","body":"Following up\n**Deferred: Release**\nNeed a date.","state":null,"note":null},
  {"title":"Release","body":"> **Deferred: Release**\n> Need a date.","state":null,"note":null},
  {"title":"Release","body":"**Deferred**\nNeed a date.","state":null,"note":null},
  {"title":"","body":"**Deferred: Which branch?**\nMissing context.","state":"deferred","note":"Missing context."},
  {"title":"Stage_1","body":"@asker\n**Deferred: Stage\\_1**\nA_B is missing.","state":"deferred","note":"A_B is missing."},
  {"title":"Straße","body":"**Deferred: STRASSE**\nPlease clarify.","state":"deferred","note":"Please clarify."},
  {"title":"I","body":"**Deferred: ı**\nPlease clarify.","state":null,"note":null},
  {"title":"Release","body":"**Answers: Release**\n- **Which branch?** main\n- **Additional notes:** Prefer Friday","state":"answered","note":null},
  {"title":"Release","body":"@asker **Answers: Release**\n- **Which branch?** main\n- **Additional notes:** Prefer Friday","state":"answered","note":null},
  {"title":"Release","body":"**Answers: Release**\n- **Which branch?** main\n- **Extra line:** nope","state":null,"note":null},
  {"title":"Release","body":"**Answers: Release**\n- **Which branch?** main\n- **Additional notes:** a\n- **Additional notes:** b","state":null,"note":null}
];

var QUESTION_REPLY_ORDER_CASES = [
  {"title":"Release","bodies":["Checking.","**Deferred: Release**\nNeed sign-off.","**Answers: Release**\n- **Which branch?** main"],"state":"deferred","note":"Need sign-off."},
  {"title":"Release","bodies":["Checking.","**Answers: Release**\n- **Which branch?** main","**Deferred: Release**\nNeed sign-off."],"state":"answered","note":null}
];
