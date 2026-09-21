# Submission summary

Same details as the separate `<roll>_submission.pdf` (assignment section 19.3).

```
Full name: M Shayan Khan
Roll number: i210484
Class / section: Ai-Cs-B
University email: i210484@nu.edu.pk
GitHub username: khan-shayan9
Agent name: TriageDesk
Domain: Support-ticket triage (domain 11), sandbox helpdesk

GitHub repository URL: https://github.com/khan-shayan9/Agentic-A1 (private)
Final commit hash: (git rev-parse HEAD)
Working agent interface: https://shayan-agentic-a1.onrender.com/
Health endpoint (GET): https://shayan-agentic-a1.onrender.com/health
Arena endpoint (POST): https://shayan-agentic-a1.onrender.com/arena/run
Manifest endpoint (GET): https://shayan-agentic-a1.onrender.com/arena/manifest
API documentation: https://shayan-agentic-a1.onrender.com/docs

Hosting provider: Render (free web service)
Default model / provider: gemini-3.5-flash-lite / Google Gemini API
Other available models: gemini-3.1-flash-lite (also the automatic fallback after a 429/503/timeout)
Example input: "Escalate Sara's ticket to high priority." then, in the same chat, "T-105"
Expected result: first reply asks which ticket (Sara Malik has T-101 and T-105; status needs_clarification); after "T-105" the agent sets T-105 to high priority (status completed)
Cold-start / restart limitations: the free Render instance sleeps when idle, so the first request can take about a minute; chat history, chat sandboxes and the daily call counter are in memory and reset on restart (single worker)
Public test results: evaluation/results/public_results_local.md and evaluation/results/public_results_deployed.md
```

Model comparison: `evaluation/results/model_comparison.md`. Setup, design and limitations: `README.md`.

Submit `<roll>.zip` and `<roll>_submission.pdf` in Google Classroom, then click Turn in. The ZIP contains one `<roll>/` project folder including this file.
