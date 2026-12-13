import base64
from pathlib import Path
import sqlite3
import streamlit as st
from database import db_session

DRINK_CATEGORIES = {"coffee", "drinks", "non-coffee", "milktea"}
SIZE_OPTIONS = ["Small (8 oz)", "Medium (12 oz)", "Large (16 oz)"]
SIZE_META = {
    "Small (8 oz)": {"label": "Small", "oz": "8 oz", "scale": 8.0 / 12.0},
    "Medium (12 oz)": {"label": "Medium", "oz": "12 oz", "scale": 1.0},
    "Large (16 oz)": {"label": "Large", "oz": "16 oz", "scale": 16.0 / 12.0},
}


def _is_drink_category(category_name: str) -> bool:
    return (category_name or "").strip().lower() in DRINK_CATEGORIES


def _calc_size_price(base_price: float, size_option: str, large_addon: float = 30.0) -> float:
    """Calculates selling price per size using 12oz Medium as the base price.
    Small subtracts the same amount that Large adds."""
    if size_option == "Small (8 oz)":
        return float(max(0.0, base_price - large_addon))
    if size_option == "Large (16 oz)":
        return float(base_price + large_addon)
    return float(base_price)


# ============================================================================
# 1. DATA & IMAGE HELPERS
# ============================================================================
def _ensure_pos_columns(get_conn):
    """Ensures cup size and add-on columns exist if POS loads before Admin."""
    with get_conn() as conn:
        for alter_sql in [
            "ALTER TABLE products ADD COLUMN image_url TEXT DEFAULT ''",
            "ALTER TABLE categories ADD COLUMN has_cup_sizes INTEGER DEFAULT 1",
            "ALTER TABLE products ADD COLUMN medium_addon REAL DEFAULT 15.0",
            "ALTER TABLE products ADD COLUMN large_addon REAL DEFAULT 30.0",
        ]:
            try:
                conn.execute(alter_sql)
            except sqlite3.OperationalError:
                pass


def _get_product_img_src(img_path: str) -> str:
    if not img_path:
        return ""
    if img_path.startswith(("http://", "https://")):
        return img_path

    file_path = Path(__file__).parent / img_path
    if not file_path.exists():
        return ""

    ext = file_path.suffix.lstrip(".").lower() or "jpeg"
    ext = "jpeg" if ext == "jpg" else ext
    encoded = base64.b64encode(file_path.read_bytes()).decode()
    return f"data:image/{ext};base64,{encoded}"


def _fetch_menu_data(get_conn):
    _ensure_pos_columns(get_conn)
    with get_conn() as conn:
        categories = conn.execute(
            "SELECT category_name FROM categories ORDER BY category_name"
        ).fetchall()
        products = conn.execute(
            """
            SELECT p.product_id,
                   p.product_name,
                   p.description,
                   p.price,
                   COALESCE(p.medium_addon, 15.0) AS medium_addon,
                   COALESCE(p.large_addon, 30.0) AS large_addon,
                   c.category_name,
                   COALESCE(c.has_cup_sizes, 1) AS has_cup_sizes,
                   COALESCE(p.image_url, '') AS image_url
            FROM products p
            JOIN categories c ON c.category_id = p.category_id
            WHERE p.availability = 'Available'
            ORDER BY c.category_name, p.product_name
            """
        ).fetchall()
    return [c["category_name"] for c in categories], products


def _add_to_cart(product, size_option=None):
    pid = int(product["product_id"])
    base_price = float(product["price"])
    lrg_addon = float(product.get("large_addon", 30.0))
    is_drink = _is_drink_category(product.get("category_name", ""))

    if is_drink:
        size_option = size_option or "Medium (12 oz)"
        final_price = _calc_size_price(base_price, size_option, lrg_addon)
        cart_key = f"{pid}_{size_option}"
        display_name = f"{product['product_name']} — {size_option}"
    else:
        size_option = None
        final_price = base_price
        cart_key = f"{pid}_regular"
        display_name = product["product_name"]

    cart = st.session_state["cart"]
    if cart_key in cart:
        cart[cart_key]["quantity"] += 1
    else:
        cart[cart_key] = {
            "product_id": pid,
            "base_name": product["product_name"],
            "name": display_name,
            "base_price": base_price,
            "large_addon": lrg_addon,
            "is_drink": is_drink,
            "size_option": size_option,
            "price": final_price,
            "quantity": 1,
        }


# ============================================================================
# 2. CUP SIZE & OUNCES MODAL (8oz Small / 12oz Medium Default / 16oz Large)
# ============================================================================
@st.dialog("Select Cup Size & Ounces")
def _open_size_modal(product):
    base_price = float(product["price"])
    lrg_addon = float(product.get("large_addon", 30.0))

    small_price = _calc_size_price(base_price, "Small (8 oz)", lrg_addon)
    small_diff = base_price - small_price
    small_tag = f"-₱{small_diff:,.0f}" if small_diff > 0 else "0.67× recipe"
    large_tag = f"+₱{lrg_addon:,.0f}" if lrg_addon > 0 else "1.33× recipe"

    modal_choices = [
        ("Small (8 oz)", small_tag),
        ("Medium (12 oz)", "Default • Base"),
        ("Large (16 oz)", large_tag),
    ]

    st.markdown(f"### ☕ {product['product_name']}")
    st.caption(f"Base Recipe Size: Medium (12 oz) • Base Price: ₱{base_price:,.2f}")
    st.markdown("<div style='height:8px'></div>", unsafe_allow_html=True)

    for size_opt, tag in modal_choices:
        final_price = _calc_size_price(base_price, size_opt, lrg_addon)
        btn_text = f"{size_opt}  —  ₱{final_price:,.2f} ({tag})"

        if st.button(
            btn_text,
            key=f"modal_{product['product_id']}_{size_opt}",
            type="primary" if size_opt == "Medium (12 oz)" else "secondary",
            use_container_width=True,
        ):
            _add_to_cart(product, size_option=size_opt)
            st.rerun()


# ============================================================================
# 3. DATABASE CHECKOUT & INVENTORY LOGIC (WITH 12OZ BASELINE SCALING)
# ============================================================================
def _process_checkout(user_id, cart, subtotal, discount, total, received, method):
    with db_session() as conn:
        active_cashier_id = user_id
        if active_cashier_id is None:
            row = conn.execute("SELECT user_id FROM users ORDER BY user_id LIMIT 1").fetchone()
            active_cashier_id = row["user_id"] if row else 1

        # Step A: Calculate total scaled ingredients needed across all cart items
        ingredient_needs = {}
        for item in cart.values():
            pid = item["product_id"]
            size_opt = item.get("size_option")
            scale = SIZE_META[size_opt]["scale"] if size_opt in SIZE_META else 1.0

            recipe = conn.execute(
                """
                SELECT ri.ingredient_id, ri.quantity_used, i.ingredient_name, i.quantity, i.unit
                FROM recipe_items ri
                JOIN ingredients i ON i.ingredient_id = ri.ingredient_id
                WHERE ri.product_id = ?
                """,
                (pid,),
            ).fetchall()

            for row in recipe:
                iid = row["ingredient_id"]
                ingredient_needs.setdefault(
                    iid,
                    {
                        "amount": 0.0,
                        "name": row["ingredient_name"],
                        "available": float(row["quantity"]),
                        "unit": row["unit"],
                    },
                )
                scaled_usage = float(row["quantity_used"]) * scale * item["quantity"]
                ingredient_needs[iid]["amount"] = round(
                    ingredient_needs[iid]["amount"] + scaled_usage, 4
                )

        # Step B: Verify sufficient stock before saving
        for need in ingredient_needs.values():
            if need["amount"] > need["available"]:
                raise ValueError(
                    f"Not enough {need['name']}. Needed {need['amount']:g} {need['unit']}, "
                    f"available {need['available']:g} {need['unit']}."
                )

        # Step C: Insert order header
        cur = conn.execute(
            """
            INSERT INTO orders(cashier_id, subtotal, discount, total_amount,
                               amount_received, change_amount, payment_method, status)
            VALUES(?,?,?,?,?,?,?,'Completed')
            """,
            (active_cashier_id, subtotal, discount, total, received, received - total, method),
        )
        order_id = cur.lastrowid

        # Step D: Insert order line items
        for item in cart.values():
            pid = item["product_id"]
            line_total = item["price"] * item["quantity"]
            conn.execute(
                """
                INSERT INTO order_items(order_id, product_id, quantity, unit_price, line_total)
                VALUES(?,?,?,?,?)
                """,
                (order_id, pid, item["quantity"], item["price"], line_total),
            )

        # Step E: Deduct scaled ingredients and log stock movement
        for iid, need in ingredient_needs.items():
            deduct_qty = round(need["amount"], 2)
            conn.execute(
                "UPDATE ingredients SET quantity = quantity - ?, updated_at = CURRENT_TIMESTAMP WHERE ingredient_id = ?",
                (deduct_qty, iid),
            )
            conn.execute(
                """
                INSERT INTO stock_movements(ingredient_id, user_id, movement_type, quantity, reason)
                VALUES(?, ?, 'Stock Out', ?, ?)
                """,
                (iid, active_cashier_id, deduct_qty, f"Order #{order_id} recipe usage"),
            )

        # Step F: Log cashier activity
        conn.execute(
            "INSERT INTO activity_logs(user_id, activity, description) VALUES(?, ?, ?)",
            (active_cashier_id, "Completed Order", f"Order #{order_id} — ₱{total:,.2f}"),
        )

    return order_id


# ============================================================================
# 4. UI COMPONENTS
# ============================================================================
def _render_menu_panel(category_names, products):
    with st.container(border=True):
        st.markdown("### ☕ Calm Brew Menu")
        st.caption("Filter by category and tap **+ ADD TO ORDER** to add items.")

        st.markdown('<div class="section-tag">Categories</div>', unsafe_allow_html=True)
        all_categories = ["All"] + category_names
        cat_cols = st.columns(5)
        for idx, cat in enumerate(all_categories):
            is_active = st.session_state["selected_category"] == cat
            if cat_cols[idx % 5].button(
                cat.upper(),
                key=f"cat_{cat}",
                type="primary" if is_active else "secondary",
                use_container_width=True,
            ):
                st.session_state["selected_category"] = cat
                st.rerun()

        st.divider()

        selected_cat = st.session_state["selected_category"]
        visible_products = [
            p for p in products if selected_cat == "All" or p["category_name"] == selected_cat
        ]

        if not visible_products:
            st.info("No available products in this category.")
            return

        cols = st.columns(3, gap="medium")
        for idx, product in enumerate(visible_products):
            with cols[idx % 3]:
                src = _get_product_img_src(product["image_url"])
                img_html = (
                    f'<img src="{src}" style="width:100%; height:160px; object-fit:cover; border-radius:12px; margin-bottom:10px;">'
                    if src
                    else '<div style="width:100%; height:160px; background:#7F5539; border-radius:12px; margin-bottom:10px; display:flex; align-items:center; justify-content:center; font-size:40px;">☕</div>'
                )

                st.markdown(
                    f'<div class="product-card">{img_html}'
                    f'<div style="font-size:11px; font-weight:700; color:#8B4513; text-transform:uppercase; letter-spacing:0.8px;">{product["category_name"]}</div>'
                    f'<div style="font-weight:800; font-size:16px; color:#2C1E16; margin:3px 0;">{product["product_name"]}</div>'
                    f'<div style="font-weight:700; font-size:15px; color:#5C4033;">₱{product["price"]:,.2f}</div>'
                    f"</div>",
                    unsafe_allow_html=True,
                )
                if st.button("+ ADD TO ORDER", key=f"add_{product['product_id']}", type="primary", use_container_width=True):
                    prod_dict = dict(product)
                    if _is_drink_category(prod_dict.get("category_name", "")):
                        _open_size_modal(prod_dict)
                    else:
                        _add_to_cart(prod_dict)
                        st.rerun()


def _render_receipt_summary():
    receipt = st.session_state.get("last_receipt")
    if not receipt:
        return

    st.divider()
    st.success(f"Order #{receipt['order_id']} completed!")
    st.markdown(f"#### Receipt — Order #{receipt['order_id']}")
    for item in receipt["items"]:
        st.write(f"{item['name']} × {item['quantity']} — ₱{item['price'] * item['quantity']:,.2f}")
    st.write(f"Subtotal: ₱{receipt['subtotal']:,.2f}")
    st.write(f"Discount: ₱{receipt['discount']:,.2f}")
    st.markdown(f"**Total: ₱{receipt['total']:,.2f}**")
    st.write(
        f"Payment: {receipt['method']} | Received: ₱{receipt['received']:,.2f} | "
        f"Change: ₱{receipt['change']:,.2f}"
    )
    if st.button("Clear Receipt", use_container_width=True):
        st.session_state.pop("last_receipt", None)
        st.rerun()


def _render_order_panel(user_id):
    with st.container(border=True):
        st.markdown("### 🧾 Current Order")
        cart = st.session_state["cart"]

        if not cart:
            st.markdown(
                '<div class="cart-item-card" style="padding:26px 14px; text-align:center; color:#7F5539; font-size:14px;">'
                "No items in the order yet.<br>Tap <b>+ ADD TO ORDER</b> on the left to start.</div>",
                unsafe_allow_html=True,
            )
        else:
            for cart_key, item in list(cart.items()):
                item_total = item["price"] * item["quantity"]
                st.markdown(
                    f'<div class="cart-item-card">'
                    f'<div style="display:flex; justify-content:space-between; align-items:center;">'
                    f'<span style="font-weight:800; font-size:15px; color:#2C1E16;">{item["name"]}</span>'
                    f'<span style="font-weight:800; font-size:15px; color:#8B4513;">₱{item_total:,.2f}</span>'
                    f"</div>"
                    f'<div style="font-size:12.5px; color:#6F4E37; margin-top:2px;">₱{item["price"]:,.2f} each × {item["quantity"]}</div>'
                    f"</div>",
                    unsafe_allow_html=True,
                )
                b1, b2, b3 = st.columns([1, 1, 1.2])
                if b1.button("− 1", key=f"dec_{cart_key}", use_container_width=True):
                    if item["quantity"] > 1:
                        cart[cart_key]["quantity"] -= 1
                    else:
                        del cart[cart_key]
                    st.rerun()
                if b2.button("+ 1", key=f"inc_{cart_key}", use_container_width=True):
                    cart[cart_key]["quantity"] += 1
                    st.rerun()
                if b3.button("Remove", key=f"rem_{cart_key}", use_container_width=True):
                    del cart[cart_key]
                    st.rerun()

                # Inline Size Selector right inside Current Order for drink categories
                if item.get("is_drink"):
                    current_size = item.get("size_option") or "Medium (12 oz)"
                    new_size = st.selectbox(
                        "Size",
                        SIZE_OPTIONS,
                        index=SIZE_OPTIONS.index(current_size),
                        key=f"size_sel_{cart_key}",
                    )
                    if new_size != current_size:
                        base_p = float(item.get("base_price", item["price"]))
                        lrg_a = float(item.get("large_addon", 30.0))
                        new_price = _calc_size_price(base_p, new_size, lrg_a)
                        new_key = f"{item['product_id']}_{new_size}"

                        updated_item = dict(item)
                        updated_item["size_option"] = new_size
                        updated_item["price"] = new_price
                        updated_item["name"] = f"{item.get('base_name', item['name'])} — {new_size}"

                        del cart[cart_key]
                        if new_key in cart:
                            cart[new_key]["quantity"] += updated_item["quantity"]
                        else:
                            cart[new_key] = updated_item
                        st.rerun()

        st.divider()
        st.markdown('<div class="section-tag">Order Summary</div>', unsafe_allow_html=True)

        subtotal = sum(item["price"] * item["quantity"] for item in cart.values())
        discount = st.number_input(
            "Discount (₱)",
            min_value=0.0,
            max_value=float(subtotal),
            value=0.0,
            step=5.0,
        )
        total = max(0.0, subtotal - discount)

        st.markdown(
            f'<div class="receipt-row"><span>Subtotal</span><span>₱{subtotal:,.2f}</span></div>'
            f'<div class="receipt-row"><span>Discount</span><span>- ₱{discount:,.2f}</span></div>'
            f'<div class="receipt-total"><span>TOTAL</span><span style="color:#198754;">₱{total:,.2f}</span></div>',
            unsafe_allow_html=True,
        )

        st.divider()
        st.markdown('<div class="section-tag">Payment</div>', unsafe_allow_html=True)

        pay_cols = st.columns(3)
        for idx, method in enumerate(["Cash", "GCash", "Card"]):
            is_selected = st.session_state["payment_method"] == method
            if pay_cols[idx].button(
                method,
                key=f"pay_{method}",
                type="primary" if is_selected else "secondary",
                use_container_width=True,
            ):
                st.session_state["payment_method"] = method
                st.rerun()

        method = st.session_state["payment_method"]
        if method == "Cash":
            received = st.number_input(
                "Cash Received (₱)",
                min_value=0.0,
                value=float(total),
                step=10.0,
            )
            change_amount = max(0.0, received - total)
            st.markdown(
                f'<div class="change-banner">'
                f"<span>Change</span>"
                f'<span style="color:#8B4513;">₱{change_amount:,.2f}</span>'
                f"</div>",
                unsafe_allow_html=True,
            )
        else:
            received = total
            st.caption(f"Exact amount (₱{total:,.2f}) will be charged via {method}.")

        if cart and received < total:
            st.warning("Cash received is less than the total due.")

        if st.button(
            "✓ COMPLETE ORDER",
            type="primary",
            use_container_width=True,
            disabled=(not cart or received < total),
        ):
            try:
                order_id = _process_checkout(user_id, cart, subtotal, discount, total, received, method)
                st.session_state["last_receipt"] = {
                    "order_id": order_id,
                    "items": [dict(x) for x in cart.values()],
                    "subtotal": subtotal,
                    "discount": discount,
                    "total": total,
                    "received": received,
                    "change": received - total,
                    "method": method,
                }
                st.session_state["cart"] = {}
                st.rerun()
            except ValueError as exc:
                st.error(str(exc))
            except Exception as exc:
                st.error(f"Order was not saved. Details: {exc}")

        if cart:
            if st.button("CLEAR ENTIRE ORDER", use_container_width=True):
                st.session_state["cart"] = {}
                st.rerun()

        _render_receipt_summary()


# ============================================================================
# 5. MAIN ENTRY POINT
# ============================================================================
def render_pos_terminal(user_id, get_conn):
    st.markdown(
        """
        <style>
        div[data-testid="stColumn"] > div[data-testid="stVerticalBlock"] > div[data-testid="stVerticalBlockBorderWrapper"],
        div[data-testid="stColumn"] div[data-testid="stVerticalBlock"][style*="border"],
        div[data-testid="stColumn"] div[data-testid="stLayoutWrapper"] > div[data-testid="stVerticalBlock"] {
            background-color: #FFFFFF !important;
            border-radius: 16px !important;
            padding: 18px !important;
        }
        </style>
        """,
        unsafe_allow_html=True,
    )

    st.session_state.setdefault("cart", {})
    st.session_state.setdefault("selected_category", "All")
    st.session_state.setdefault("payment_method", "Cash")

    categories, products = _fetch_menu_data(get_conn)
    if not products:
        st.info("There are no available products yet. Ask the administrator to add menu items.")
        return

    menu_col, order_col = st.columns([1.65, 1], gap="large")
    with menu_col:
        _render_menu_panel(categories, products)
    with order_col:
        _render_order_panel(user_id)