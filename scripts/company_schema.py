"""Canonical shared seed schema: PR #106 plus company metadata."""

SCHEMA = {
    "approvals": """CREATE TABLE approvals (
            approval_id TEXT PRIMARY KEY,
            run_id TEXT NOT NULL,
            kind TEXT NOT NULL,
            title TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            requested_by TEXT NOT NULL,
            approver_user_id TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending_approval',
            created_at TEXT NOT NULL,
            decided_at TEXT,
            decision_note TEXT
        )""",
    "customers": """CREATE TABLE customers (
            customer_id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            phone TEXT NOT NULL UNIQUE,
            email TEXT,
            tier TEXT NOT NULL DEFAULT 'standard'
    CHECK(tier IN ('standard','silver','gold','platinum')),
            points INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        )""",
    "orders": """CREATE TABLE orders (
            order_id TEXT PRIMARY KEY,
            branch TEXT NOT NULL,
            customer_id TEXT,
            order_date TEXT NOT NULL,
            total_amount INTEGER NOT NULL,
            payment_method TEXT NOT NULL,
            items_json TEXT NOT NULL,
            FOREIGN KEY (customer_id) REFERENCES customers (customer_id)
        )""",
    "attendance": """CREATE TABLE attendance (
            attendance_id TEXT PRIMARY KEY,
            employee_id TEXT NOT NULL,
            branch TEXT NOT NULL,
            work_date TEXT NOT NULL,
            check_in TEXT,
            check_out TEXT,
            status TEXT NOT NULL,
            FOREIGN KEY (employee_id) REFERENCES employees (employee_id)
        )""",
    "employees": """CREATE TABLE employees (
            employee_id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            department TEXT NOT NULL,
            role TEXT NOT NULL
    CHECK(role IN ('staff','manager','director','admin')),
            branch TEXT NOT NULL,
            email TEXT NOT NULL UNIQUE,
            phone TEXT NOT NULL,
            telegram_id TEXT,
            status TEXT NOT NULL DEFAULT 'active'
    CHECK(status IN ('active','inactive')),
            joined_date TEXT NOT NULL
        ,
    manager_id TEXT REFERENCES employees(employee_id))""",
    "leave_balance": """CREATE TABLE leave_balance (
            employee_id TEXT NOT NULL,
            year INTEGER NOT NULL,
            annual_leave_total INTEGER NOT NULL DEFAULT 12,
            annual_leave_used INTEGER NOT NULL DEFAULT 0,
            annual_leave_remaining INTEGER NOT NULL DEFAULT 12,
            PRIMARY KEY (employee_id,
    year),
            FOREIGN KEY (employee_id) REFERENCES employees (employee_id)
        )""",
    "leave_requests": """CREATE TABLE leave_requests (
            request_id TEXT PRIMARY KEY,
            employee_id TEXT NOT NULL,
            date_from TEXT NOT NULL,
            date_to TEXT NOT NULL,
            reason TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending_approval',
            approval_id TEXT,
            created_at TEXT NOT NULL,
            FOREIGN KEY (employee_id) REFERENCES employees (employee_id)
        )""",
    "payroll": """CREATE TABLE payroll (
            employee_id TEXT NOT NULL,
            month TEXT NOT NULL,
            base_salary INTEGER NOT NULL,
            allowance INTEGER NOT NULL DEFAULT 0,
            deductions INTEGER NOT NULL DEFAULT 0,
            actual_salary INTEGER NOT NULL,
            PRIMARY KEY (employee_id,
    month),
            FOREIGN KEY (employee_id) REFERENCES employees (employee_id)
        )""",
    "shifts": """CREATE TABLE shifts (
            shift_id TEXT PRIMARY KEY,
            employee_id TEXT NOT NULL,
            branch TEXT NOT NULL,
            shift_date TEXT NOT NULL,
            shift_type TEXT NOT NULL,
            start_time TEXT NOT NULL,
            end_time TEXT NOT NULL,
            FOREIGN KEY (employee_id) REFERENCES employees (employee_id)
        )""",
    "items": """CREATE TABLE items (
            sku TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            unit TEXT NOT NULL,
            min_stock_level INTEGER NOT NULL DEFAULT 10,
            category TEXT NOT NULL
        )""",
    "stock_requests": """CREATE TABLE stock_requests (
            request_id TEXT PRIMARY KEY,
            sku TEXT NOT NULL,
            branch TEXT NOT NULL,
            quantity INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending_approval',
            approval_id TEXT,
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            FOREIGN KEY (sku) REFERENCES items (sku)
        )""",
    "stocks": """CREATE TABLE stocks (
            sku TEXT NOT NULL,
            branch TEXT NOT NULL,
            quantity INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (sku,
    branch),
            FOREIGN KEY (sku) REFERENCES items (sku)
        )""",
    "entries": """CREATE TABLE entries (
            entry_id TEXT PRIMARY KEY,
            entry_date TEXT NOT NULL,
            account_debit TEXT NOT NULL,
            account_credit TEXT NOT NULL,
            amount INTEGER NOT NULL,
            description TEXT NOT NULL,
            reference_doc TEXT,
            status TEXT NOT NULL DEFAULT 'draft'
        )""",
    "invoices": """CREATE TABLE invoices (
            invoice_no TEXT,
            supplier_tax_code TEXT NOT NULL,
            po_no TEXT,
            invoice_date TEXT NOT NULL,
            total_amount INTEGER NOT NULL,
            vat_amount INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'received',
            file_path TEXT,
            PRIMARY KEY (invoice_no,
    supplier_tax_code),
            FOREIGN KEY (supplier_tax_code) REFERENCES suppliers (tax_code),
            FOREIGN KEY (po_no) REFERENCES purchase_orders (po_no)
        )""",
    "payment_requests": """CREATE TABLE payment_requests (
            request_id TEXT PRIMARY KEY,
            approval_id TEXT NOT NULL,
            po_no TEXT,
            supplier_tax_code TEXT NOT NULL,
            amount INTEGER NOT NULL,
            reason TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending_approval'
    CHECK(status='pending_approval'),
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            FOREIGN KEY (supplier_tax_code) REFERENCES suppliers (tax_code)
        )""",
    "purchase_orders": """CREATE TABLE purchase_orders (branch TEXT NOT NULL REFERENCES branches(branch_id),
            po_no TEXT PRIMARY KEY,
            supplier_tax_code TEXT NOT NULL,
            order_date TEXT NOT NULL,
            total_amount INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'open'
    CHECK(status IN ('open','partial','received','closed')),
            items_json TEXT NOT NULL,
            FOREIGN KEY (supplier_tax_code) REFERENCES suppliers (tax_code)
        )""",
    "receipts": """CREATE TABLE receipts (branch TEXT NOT NULL REFERENCES branches(branch_id),
            receipt_no TEXT PRIMARY KEY,
            po_no TEXT NOT NULL,
            receipt_date TEXT NOT NULL,
            received_by TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'completed',
            items_json TEXT NOT NULL,
            FOREIGN KEY (po_no) REFERENCES purchase_orders (po_no)
        )""",
    "suppliers": """CREATE TABLE suppliers (
            tax_code TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            address TEXT NOT NULL,
            bank_account TEXT NOT NULL,
            bank_name TEXT NOT NULL,
            contact_person TEXT,
            phone TEXT,
            email TEXT
        )""",
    "company": """CREATE TABLE company (company_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    fictional INTEGER NOT NULL
    CHECK(fictional=1),
    as_of TEXT NOT NULL,
    currency TEXT NOT NULL,
    contact_email TEXT NOT NULL)""",
    "branches": """CREATE TABLE branches (branch_id TEXT PRIMARY KEY,
    name TEXT NOT NULL)""",
    "departments": """CREATE TABLE departments (department_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    manager_id TEXT NOT NULL REFERENCES employees(employee_id))""",
    "products": """CREATE TABLE products (product_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    price INTEGER NOT NULL
    CHECK(price>=0))""",
}

DATABASES = {
    "approvals.db": ("approvals",),
    "crm.db": ("customers", "orders"),
    "hr.db": (
        "attendance",
        "employees",
        "leave_balance",
        "leave_requests",
        "payroll",
        "shifts",
        "company",
        "branches",
        "departments",
    ),
    "inventory.db": (
        "items",
        "stock_requests",
        "stocks",
        "company",
        "branches",
        "departments",
        "employees",
        "products",
        "suppliers",
        "purchase_orders",
        "receipts",
    ),
    "ledger.db": (
        "entries",
        "invoices",
        "payment_requests",
        "purchase_orders",
        "receipts",
        "suppliers",
        "company",
        "branches",
        "departments",
        "employees",
    ),
}
