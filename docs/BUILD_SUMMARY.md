# MedLens — Build Summary

*Campus to Cloud Hackathon, Techfest IIT Bombay × AWS — Round 1*

**Team:** Nebula Nomads (TM-9890B209505) — Ishaan Singh, Akanksha Singh, Faaz Khan, Arnav Mankawade

## AWS architecture

```
Phone browser ── CloudFront ──┬── S3 (static site, private, OAC)
                              └── /api/* ── API Gateway (HTTP API, throttled) ── Lambda (Python 3.12)
                                                                                ├── Textract (OCR)
                                                                                ├── Polly (Hindi / English audio)
                                                                                └── DynamoDB (shared lists, TTL; daily usage caps)
```

| AWS service | What it does in MedLens |
|---|---|
| Amazon Textract | Reads printed prescription photos (`DetectDocumentText`). Fallback: on-device Tesseract.js, labelled in the app. [TODO: confirm Textract is enabled on our account before submitting] |
| AWS Lambda (Python 3.12) | Parses medicines and dosage, looks up explanations, matches Jan Aushadhi generics, finds Kendras |
| Amazon Polly | Reads explanations aloud (neural voice, Hindi and Indian English) |
| Amazon API Gateway (HTTP API) | Public API with rate limiting to stay inside the Free Tier |
| Amazon DynamoDB | Shareable medicine lists that auto-delete after 30 days (TTL) |
| Amazon S3 + CloudFront | Hosts the mobile-friendly web app at one HTTPS URL |
| CloudWatch Logs | Function logs, 7-day retention |

**Security and cost guardrails:** the public API can't be used as a free text-to-speech service
(spoken text is built from our reference file), daily caps on Textract and Polly with an
on-device OCR fallback, file-signature checks before paying for OCR, share links that store only
names and counts, validated inputs, private S3 behind CloudFront, least-privilege IAM.

Infrastructure as code: one AWS SAM template (`infra/template.yaml`). Stack region: [TODO: eu-north-1 now — move to ap-south-1 Mumbai?]; Textract and Polly are called in ap-south-1.
Region, budget alarm and Free Tier usage: [TODO: confirm after deploy].

**What is live vs. limited**
- Live: photo → OCR → medicine identification → explanation in 3 languages → audio → generic match → savings → Kendras → share.
- Limited: 14 medicines explained; tablets/capsules only; handwriting reads poorly
  (users can type or correct); no Marathi audio (Polly has no Marathi voice).
- Data: generic prices from the official PMBJP product list [TODO: confirm imported]; brand MRPs from [TODO: source].

**What's next:** more medicines and languages, dosage reminders from the parsed schedule, pharmacist
review workflow, [TODO: testing with real users or pharmacists, if planned].

**Links:** Live app: https://d13yy3mzvdlmrz.cloudfront.net [TODO: check it opens after the final deploy] · Repo: https://github.com/Blop77/Claude · Video: [TODO]

## How we built it

| When | What |
|---|---|
| 25 Nov | First version (SastiDawa: Jan Aushadhi generic finder) with exact salt + strength + form matching, then pivoted the same day to MedLens: explain each medicine in English, Hindi and Marathi. One SAM template for the whole stack. |
| 25 Nov | Textract and Polly called in Mumbai (ap-south-1); on-device Tesseract.js fallback when Textract is unavailable; clear AWS error codes. |
| 25 Nov | Mobile-first frontend redesign (Faaz); automated demo-video recorder that uses real Polly audio. |
| 29 Nov | Security and cost hardening: the public API can't be used as free text-to-speech, daily Textract/Polly caps, file checks before OCR, safer share links, CloudFront security headers, validated inputs. 43 automated tests and GitHub Actions CI. |
| 29–30 Nov | [TODO: real PMBJP prices and Kendras imported; final deploy; video recorded] |

Code: Python (Lambda), plain HTML/CSS/JS (no build step), AWS SAM. Tests run offline with no AWS keys (`python3 -m unittest discover -s tests`).
