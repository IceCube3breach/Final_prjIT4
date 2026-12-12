import base64
from pathlib import Path
import sqlite3
import streamlit as st
from database import db_session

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


def _add_to_cart(product, size_label=None, oz=None, addon=0.0):
    pid = int(product["product_id"])
    base_price = float(product["price"])
    final_price = base_price + float(addon)

    if size_label and oz:
        size_text = f"{size_label} ({oz})"
        cart_key = f"{pid}_{oz}"
        display_name = f"{product['product_name']} — {size_text}"
    else:
        cart_key = f"{pid}_regular"
        display_name = product["product_name"]

    cart = st.session_state["cart"]
    if cart_key in cart:
        cart[cart_key]["quantity"] += 1
    else:
        cart[cart_key] = {
            "product_id": pid,
            "name": display_name,
            "price": final_price,
            "quantity": 1,
        }


# ============================================================================
# 2. CUP SIZE & OUNCES MODAL
# ============================================================================
@st.dialog("Select Cup Size & Ounces")
def _open_size_modal(product):
    base_price = float(product["price"])
    med_addon = float(product.get("medium_addon", 15.0))
    lrg_addon = float(product.get("large_addon", 30.0))

    size_options = [
        {"label": "Small", "oz": "12 oz", "addon": 0.0},
        {"label": "Medium", "oz": "16 oz", "addon": med_addon},
        {"label": "Large", "oz": "22 oz", "addon": lrg_addon},
    ]

    st.markdown(f"### ☕ {product['product_name']}")
    st.caption(f"Base Price (12 oz): ₱{base_price:,.2f} • Choose cup size:")
    st.markdown("<div style='height:8px'></div>", unsafe_allow_html=True)

    for opt in size_options:
        final_price = base_price + opt["addon"]
        addon_tag = f"+₱{opt['addon']:,.0f}" if opt["addon"] > 0 else "Base"
        btn_text = f"{opt['label']} ({opt['oz']})  —  ₱{final_price:,.2f} ({addon_tag})"

        if st.button(
            btn_text,
            key=f"modal_{product['product_id']}_{opt['oz']}",
            type="primary",
            use_container_width=True,
        ):
            _add_to_cart(product, size_label=opt["label"], oz=opt["oz"], addon=opt["addon"])
            st.rerun()


# ============================================================================
# 3. DATABASE CHECKOUT & INVENTORY LOGIC
# ============================================================================
def _process_checkout(user_id, cart, subtotal, discount, total, received, method):
    with db_session() as conn:
        active_cashier_id = user_id
        if active_cashier_id is None:
            row = conn.execute("SELECT user_id FROM users ORDER BY user_id LIMIT 1").fetchone()
            active_cashier_id = row["user_id"] if row else 1

        # Step A: Calculate total ingredients needed across all cart items
        ingredient_needs = {}
        for item in cart.values():
            pid = item["product_id"]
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
                ingredient_needs[iid]["amount"] += float(row["quantity_used"]) * item["quantity"]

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

        # Step E: Deduct ingredients and log stock movement
        for iid, need in ingredient_needs.items():
            conn.execute(
                "UPDATE ingredients SET quantity = quantity - ?, updated_at = CURRENT_TIMESTAMP WHERE ingredient_id = ?",
                (need["amount"], iid),
            )
            conn.execute(
                """
                INSERT INTO stock_movements(ingredient_id, user_id, movement_type, quantity, reason)
                VALUES(?, ?, 'Stock Out', ?, ?)
                """,
                (iid, active_cashier_id, need["amount"], f"Order #{order_id} recipe usage"),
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
                    else '<div style="width:100%; height:160px; background:#F5EBE0; border-radius:12px; margin-bottom:10px; display:flex; align-items:center; justify-content:center; font-size:40px;">☕</div>'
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
                    if int(prod_dict.get("has_cup_sizes", 1)) == 1:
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