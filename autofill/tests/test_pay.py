"""Finding the pay in a description, using wording from real postings."""

import unittest
from unittest import mock

from autofill import pay, postings


class Pay(unittest.TestCase):
    def check(self, cases):
        for text, want in cases:
            with self.subTest(text):
                self.assertEqual(pay.find(text), want)

    def test_hourly(self):
        self.check([
            ("Pay range: $21.00- $25.00/HR ABOUT THE JOB", "$21–$25 / hour"),
            ("The expected wage for this role is $35/hr USD.", "$35 / hour"),
            ("Hourly Salary USD 35.00 - 41.00 in California", "$35–$41 / hour"),
            ("The expected hourly rate for this position is 20 USD – 71 USD.", "$20–$71 / hour"),
            ("Intern wages range from $27/hour to $50/hour.", "$27–$50 / hour"),
            ("Target Hourly Base Salary Range: $24.00 -26.00 USD", "$24–$26 / hour"),
            ("The hourly rate range in the selected city is $60- $60.", "$60 / hour"),
            ("The salary range for this role is: $18 - $46", "$18–$46 / hour"),
            ("Hourly Rate Range: $29.75 to $39.00 CAD", "CA$29.75–CA$39 / hour")])

    def test_annual_and_other_periods(self):
        self.check([
            ("Salary Range: $ 38,100 - $ 57,200", "$38,100–$57,200 / year"),
            ("range for this position is $55,200.00 to $126,000.00 (annualized USD).", "$55,200–$126,000 / year"),
            ("Base pay is $40-50k", "$40,000–$50,000 / year"),
            ("Compensation\n$108.4K – $162.6K", "$108,400–$162,600 / year"),
            ("Pay: £5,417 a month (£65,000 a year, pro rata)", "£65,000 / year"),
            ("Monthly Salary Range: Bachelor's - $3,900 - $5,000 • Master's - $6,000 • PhD - $7,300", "$3,900–$5,000 / month"),
            ("Salary Range: $2,200.68 - $2,288.52 Bi-Weekly", "$2,200.68–$2,288.52 / two weeks")])

    def test_several_amounts_leave_out_graduate_pay(self):
        self.check([
            ("Hourly rate info: $20-30 for undergrad $25-50 for post-grad and PhD", "$20–$30 / hour"),
            ("Undergraduate Internships ($26.94/hour - $32.41/hour) • Masters Internships ($35.34/hour - $37.73/hour)", "$26.94–$32.41 / hour"),
            ("PhD intern pay: $60/hour", "$60 / hour")])

    def test_money_that_is_not_pay(self):
        self.check([
            ("", ""), ("Competitive pay and benefits.", ""),
            ("annual revenue generally ranging from $200 million to $2 billion", ""),
            ("reported annual revenues of approximately $17.2 billion", ""),
            ("Life Insurance up to 5x Salary with $1M Cap", ""),
            ("has grown to $20M in booked revenue across 300+ clients", ""),
            ("paid internship with a $20,000 scholarship", ""),
            ("a $2,000 completion bonus on top of your salary", ""),
            ("Work 40 hours per week for 12 weeks", "")])

    def test_ashby_pay_field_is_used(self):
        job = "0a1b2c3d-1111-2222-3333-444455556666"
        board = {"jobs": [{"id": job, "title": "SWE Intern", "descriptionPlain": "Build things.", "compensation": {"compensationTierSummary": "$40 – $50 per hour"}}]}
        with mock.patch.object(postings, "_json", return_value=board):
            d = postings.details(f"https://jobs.ashbyhq.com/acme/{job}")
        self.assertEqual(pay.find(d["description"]), "$40–$50 / hour")


if __name__ == "__main__":
    unittest.main()
