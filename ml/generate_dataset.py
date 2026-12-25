import os
import random
from datetime import datetime, timedelta
import numpy as np
import pandas as pd

def generate_pakistani_sme_dataset(output_dir="data", seed=42):
    random.seed(seed)
    np.random.seed(seed)
    os.makedirs(output_dir, exist_ok=True)

    banks = ["HBL", "Meezan Bank", "Bank Alfalah", "UBL"]

    templates = {
        "Client Payment": {
            "type": "income",
            "patterns": [
                "IBFT CR FROM {} ENTERPRISES INV #{}",
                "RAAST CR {} TRADERS PAYMENT",
                "WIRE TRANSFER {} TECH SOLUTIONS",
                "CHEQUE DEPOSIT {} TEXTILES LTD",
                "ONLINE TRANSFER CLIENT {} MILESTONE",
                "EXPORT REMITTANCE {} UPWORK",
                "POS SETTLEMENT DAILY SALES BATCH {}",
                "IBFT CR {} SERVICES PVT LTD"
            ],
            "amount_range": (25000, 65000)
        },
        "Salary": {
            "type": "expense",
            "patterns": [
                "SALARY TRANSFER {} STAFF PAYROLL",
                "IBFT DR MONTHLY SALARY {}",
                "PAYROLL DISBURSEMENT EMP #{}",
                "STAFF WAGES & ALLOWANCES {}",
                "IBFT DR {} MONTHLY PAY",
                "ACCOUNTANT RETAINER FEE {}"
            ],
            "amount_range": (65000, 145000)
        },
        "Rent": {
            "type": "expense",
            "patterns": [
                "OFFICE RENT JOHAR TOWN LAHORE {}",
                "MONTHLY COMMERCIAL RENT CHEQUE #{}",
                "WAREHOUSE LEASE PAYMENT {}",
                "COWORKING SPACE RENT ARFA TOWER {}",
                "IBFT DR {} PROPERTY LEASE",
                "BUILDING MAINTENANCE & RENT {}"
            ],
            "amount_range": (135000, 155000)
        },
        "Utilities": {
            "type": "expense",
            "patterns": [
                "LESCO ELECTRICITY BILL REF #{}",
                "SNGPL GAS BILL PAYMENT {}",
                "PTCL FIBER INTERNET BILL {}",
                "NAYATEL BUSINESS INTERNET {}",
                "K-ELECTRIC COMMERCIAL BILL {}",
                "STORMFIBER OFFICE BROADBAND {}",
                "WASA WATER BILL REF #{}"
            ],
            "amount_range": (12000, 42000)
        },
        "Supplier": {
            "type": "expense",
            "patterns": [
                "SUPPLIER PAYMENT {} RAW MATERIAL",
                "INVENTORY PURCHASE {} WHOLESALE",
                "VENDOR SETTLEMENT {} PACKAGING",
                "STOCK REPLENISHMENT {} TRADERS",
                "HARDWARE & EQUIPMENT {} SYSTEMS",
                "IBFT DR {} DISTRIBUTORS INV {}"
            ],
            "amount_range": (22000, 58000)
        },
        "Loan EMI": {
            "type": "expense",
            "patterns": [
                "HBL SME LOAN INSTALLMENT EMI #{}",
                "MEEZAN CAR IJARAH RENTAL {}",
                "ALFALAH RUNNING FINANCE MARKUP {}",
                "BANK LEASE EMI AUTO DEBIT {}",
                "BUSINESS FINANCING REPAYMENT {}"
            ],
            "amount_range": (55000, 75000)
        },
        "Marketing": {
            "type": "expense",
            "patterns": [
                "META ADS FACEBOOK CAMPAIGN {}",
                "GOOGLE ADS DIGITAL MARKETING {}",
                "LINKEDIN PROMOTED POSTS {}",
                "SOCIAL MEDIA AGENCY RETAINER {}",
                "PRINTING & BANNERS PROMO {}"
            ],
            "amount_range": (12000, 35000)
        },
        "Tax & Govt": {
            "type": "expense",
            "patterns": [
                "FBR INCOME TAX CHALLAN PSID #{}",
                "PRA SALES TAX PAYMENT {}",
                "WHT WITHHOLDING TAX DEDUCTION {}",
                "SECP ANNUAL FILING FEE {}",
                "BANK FED & STAMP DUTY {}"
            ],
            "amount_range": (8000, 32000)
        },
        "Operations": {
            "type": "expense",
            "patterns": [
                "PSO FUEL CARD OFFICE TRANSPORT {}",
                "OFFICE SUPPLIES & STATIONERY {}",
                "TCS COURIER & SHIPPING {}",
                "AWS CLOUD HOSTING SUBSCRIPTION {}",
                "TEA REFRESHMENTS & GROCERY {}",
                "GENERATOR DIESEL & MAINT {}"
            ],
            "amount_range": (4000, 18000)
        }
    }

    # Realistic ambiguous/noisy OCR descriptions (~5% of dataset) so NLP model is tested realistically
    noisy_patterns = [
        ("IBFT DR {} SERVICES", "Supplier"),
        ("IBFT DR {} SERVICES", "Operations"),
        ("IBFT DR {} SERVICES", "Marketing"),
        ("POS TXN {} LAHORE", "Operations"),
        ("POS TXN {} LAHORE", "Supplier"),
        ("ATM CASH WDL {} BR", "Operations"),
        ("ONLINE BILL PAY REF {}", "Utilities"),
        ("ONLINE BILL PAY REF {}", "Tax & Govt"),
        ("CHEQUE CLEARING #{}", "Rent"),
        ("CHEQUE CLEARING #{}", "Supplier"),
    ]

    entities = [
        "AL-NOOR", "CRESCENT", "LAHORE", "PUNJAB", "APEX", "TECHWAVE",
        "MILLAT", "SITARA", "INDUS", "ZAINAB", "RAVI", "CHENAB", "PRIME"
    ]

    start_date = datetime(2025, 1, 1)
    num_days = 450
    rows = []
    balance = 2450000.0  # Starting balance PKR 24.5L

    var_cats = ["Supplier", "Marketing", "Operations", "Utilities", "Tax & Govt"]
    var_weights = [26, 14, 34, 16, 10]

    for day_idx in range(num_days):
        cur_date = start_date + timedelta(days=day_idx)
        dom = cur_date.day
        daily_events = []

        # Realistic recurring monthly cash flow structure (slight controlled burn trend)
        if dom == 1:
            daily_events.append(("Rent", 150000.0))
        if dom == 2:
            daily_events.append(("Salary", 140000.0))
            daily_events.append(("Salary", 115000.0))
            daily_events.append(("Salary", 95000.0))
        if dom == 5:
            daily_events.append(("Client Payment", round(random.uniform(360000, 410000), -2)))
        if dom == 10:
            daily_events.append(("Utilities", round(random.uniform(32000, 42000), -2)))
            daily_events.append(("Loan EMI", 65000.0))
        if dom == 15:
            daily_events.append(("Client Payment", round(random.uniform(340000, 390000), -2)))
            daily_events.append(("Supplier", round(random.uniform(75000, 95000), -2)))
        if dom == 20:
            daily_events.append(("Marketing", round(random.uniform(28000, 38000), -2)))
            daily_events.append(("Tax & Govt", round(random.uniform(18000, 26000), -2)))
        if dom == 25:
            daily_events.append(("Client Payment", round(random.uniform(330000, 380000), -2)))

        # 2 to 3 daily operational/sales transactions
        if cur_date.weekday() < 6:  # Mon-Sat
            daily_events.append(("Client Payment", round(random.uniform(16000, 28000), -2)))
            for _ in range(random.randint(1, 2)):
                cat = random.choices(var_cats, weights=var_weights, k=1)[0]
                amt = round(random.uniform(6000, 24000), -2)
                daily_events.append((cat, amt))

        for cat, amt in daily_events:
            entity = random.choice(entities)
            ref_id = random.randint(1001, 9999)
            tx_type = templates[cat]["type"]

            # Inject 4% realistic ambiguous bank strings
            if tx_type == "expense" and random.random() < 0.045:
                n_pat, n_cat = random.choice(noisy_patterns)
                desc = n_pat.format(entity if "{}" in n_pat else ref_id)
                cat = n_cat
            else:
                pattern = random.choice(templates[cat]["patterns"])
                if pattern.count("{}") == 2:
                    desc = pattern.format(entity, ref_id)
                else:
                    desc = pattern.format(entity if random.random() > 0.5 else ref_id)

            credit = amt if tx_type == "income" else 0.0
            debit = amt if tx_type == "expense" else 0.0
            balance = max(250000.0, balance + credit - debit)

            rows.append({
                "date": cur_date.strftime("%Y-%m-%d"),
                "description": desc,
                "debit": round(debit, 2),
                "credit": round(credit, 2),
                "balance": round(balance, 2),
                "category": cat,
                "type": tx_type,
                "bank": random.choice(banks)
            })

    df = pd.DataFrame(rows)
    full_path = os.path.join(output_dir, "pakistani_sme_transactions.csv")
    df.to_csv(full_path, index=False)

    # 90-day sample HBL statement CSV ready for frontend upload
    sample_df = df.tail(220)[["date", "description", "debit", "credit", "balance"]].copy()
    sample_df.columns = ["Date", "Description", "Debit", "Credit", "Balance"]
    sample_path = os.path.join(output_dir, "sample_hbl_statement.csv")
    sample_df.to_csv(sample_path, index=False)

    print(f"Generated {len(df)} transactions -> {full_path}")
    print(f"Balance range: PKR {df['balance'].min():,.0f} to PKR {df['balance'].max():,.0f}")
    return df

if __name__ == "__main__":
    generate_pakistani_sme_dataset()
