# MedLens — Idea Brief

*Campus to Cloud Hackathon, Techfest IIT Bombay × AWS — Round 1*

**Team:** Nebula Nomads (TM-9890B209505) — Ishaan Singh, Akanksha Singh, Faaz Khan, Arnav Mankawade

**Tagline:** Understand your prescription in your own language.

## Problem
A patient leaves a clinic with a prescription in English and medical shorthand (`Tab Telma 40 1-0-0`).
If they read only Hindi or Marathi, they depend on a pharmacist or relative to know what each medicine
is for and when to take it. They also usually buy the branded medicine written on the slip, even when
a Jan Aushadhi generic with the same salt is far cheaper.
[TODO: add a sourced statistic or a real story from the team]

- Households paid 39.4% of India's total health expenditure out of pocket in 2021-22 (National Health Accounts 2021-22, MoHFW).
- Jan Aushadhi medicines are priced 50–80% below leading brands, and 17,990 Kendras were open by 31 Dec 2025 (Government replies in Parliament).

## Who it's for
Patients and caregivers who are more comfortable in Hindi or Marathi than in English, especially
people on long-term medicines (diabetes, blood pressure, thyroid, cholesterol).

## Solution
Take a photo of a prescription. MedLens reads it and, for each medicine, explains in simple
English, Hindi or Marathi:
- what it's for, how to take it, common side effects and one key warning;
- when to take it, turning `1-0-1 x 30 days` into a morning / afternoon / night chart;
- read aloud in Hindi or English, for people who find reading hard.

It then shows the Jan Aushadhi medicine with the **same salt, strength and form**, the monthly saving,
and the nearest Kendra, with a WhatsApp list to show at the counter.

MedLens explains; it doesn't replace a doctor or pharmacist, and the app says so on every screen.

## Why it's trustworthy
- Explanations come from a fixed reference written for each ingredient and [TODO: reviewed by
  pharmacist NAME / not yet reviewed]. **No AI-generated medical text.**
- Generic matching is exact (all salts, strengths, dosage form); sustained-release is never swapped
  for normal release; anything uncertain is shown as "ask your pharmacist", never guessed.
- Prescription photos are processed in memory and not stored.
