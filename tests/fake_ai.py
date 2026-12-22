"""Stands in for the Anthropic API in the browser test. Usage: python tests/fake_ai.py <port>"""
import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DRAFT = {"track": "support", "summary": "Bilingual IT support professional.", "employer": ["Patient help for clinic staff"], "bullets": [{"id": "idea-downtime", "text": "Cut unplanned downtime by 99% through proactive infrastructure monitoring."}, {"id": "idea-lifecycle", "text": "Supported technology for 1,500 students and staff across multiple campuses."}],
         "cover_letter": "Dear Acme Clinics,\n\nI would like to support your staff.\n\nSincerely,\nRalph Castillo", "matches": ["Microsoft 365"], "gaps": ["ServiceNow"]}


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        asked = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        page, answer = json.dumps(asked["messages"]), DRAFT
        if "<page>" in page:
            answer = {"found": True, "title": "Help Desk Technician", "company": "Acme Clinics", "location": "Houston, TX" if "In person" in page else "United States", "pay": "$24 an hour", "job_type": "Full-time",
                      "workplace": "on-site" if "In person" in page else "remote", "ad": [{"first": 1, "last": 50}]}
        body = json.dumps({"id": "m", "type": "message", "role": "assistant", "model": asked["model"], "content": [{"type": "text", "text": json.dumps(answer)}], "stop_reason": "end_turn", "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 1}}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


ThreadingHTTPServer(("0.0.0.0", int(sys.argv[1])), Handler).serve_forever()
