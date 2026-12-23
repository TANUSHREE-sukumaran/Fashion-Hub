# FashionHub — Agentic AI-Based Fashion Retail Pricing System

FashionHub coordinates barcode product identification, live competitor marketplace research via a custom MCP server, deterministic Python financial analysis, AI recommendation explanations, Human-in-the-Loop manager approval, and a clearly labelled Mock POS integration using **LangGraph**, **FastAPI**, **CSV files**, **MCP**, and **React + Vite**.

> **System of Record Note:** Existing retail POS remains the system of record. FashionHub is a pricing intelligence & approval assistant, and Phase 10 uses a **Mock POS Integration (`MOCK_POS_DEMO`)** for demonstration.

---

## Architecture

1. **Product Identification (`backend/app/services/product_lookup.py`)**:
   - Searches `backend/data/supplier_products.csv` first.
   - Supports manually entered products in the supplier products CSV and public external barcode lookup (`UPCitemdb` trial API).
   - Never rejects unknown barcodes; prompts for manual entry (`brand`, `product_name`, `category`, `gender_segment`, `size`, `colour`, `mrp`, `purchase_cost`).
2. **Competitor Research Agent (`backend/app/services/competitor_agent.py` + `mcp_server/`)**:
   - Invokes the custom **FashionHub MCP Server** (`mcp_server/server.py`) over MCP `stdio` (with in-process fallback).
   - Searches **Myntra** and **AJIO** first, then **Amazon India** and **Flipkart**, filtering out unrelated matches and gracefully handling anti-bot blocks without ever fabricating prices.
3. **Python Price Analysis Engine (`backend/app/services/pricing_engine.py`)**:
   - Computes average competitor price, selling price, profit, profit margin %, discount %, and MRP/cost constraints purely in Python.
4. **Pricing Recommendation Agent (`backend/app/services/recommendation_agent.py`)**:
   - Explains the Python calculations using `GROQ_API_KEY`, `OPENAI_API_KEY`, or `GEMINI_API_KEY` (`GEMINI_API_KEY_ALT` fallback) when configured in `.env`, or a deterministic explanation grounded in Python results when no API key is set.
5. **LangGraph Workflow (`backend/app/services/workflow.py`)**:
   - Coordinates the two AI agents, Python pricing engine, and Human-in-the-Loop `manager_approval` pause (`interrupt_before=["manager_approval"]`).
6. **Manager Approval & Mock POS Integration (`backend/app/routes/pricing.py`, `backend/app/services/pos_integration.py`)**:
   - Managers can **Approve**, **Modify & Approve** (recalculating Python metrics), or **Reject**. Decisions, workflow history, and POS sync logs are persisted in CSV files.

## CSV Data Files

- `backend/data/supplier_products.csv` stores supplier and manually entered products, including selling prices.
- `backend/data/workflow_history.csv` stores pricing recommendations, analysis, workflow status, and timestamps.
- `backend/data/manager_decisions.csv` stores manager approval, modification, and rejection decisions.
- `backend/data/pos_sync_logs.csv` stores approved-price POS sync records and sync timestamps.

---

## Environment Setup

1. Configure environment variables in `.env` at the project root (`APP_NAME`, `APP_VERSION`, `DEBUG`, optional `GROQ_API_KEY` / `GROQ_API_KEY_ALT` / `OPENAI_API_KEY` / `GEMINI_API_KEY` / `GEMINI_API_KEY_ALT`, model settings `GROQ_MODEL` / `GROQ_MODEL_ALT` / `GEMINI_MODEL` / `GEMINI_MODEL_ALT`, and timeouts).
2. Never commit `.env` or real API keys.

---

## Running the Application

### 1. Backend (FastAPI)
```powershell
& "D:\Retail Pricing\.venv\Scripts\python.exe" -m uvicorn backend.app.main:app --port 8002
```
API docs: `http://127.0.0.1:8002/docs`

### 2. Custom MCP Server (Standalone Check / Client Mode)
```powershell
& "D:\Retail Pricing\.venv\Scripts\python.exe" -m mcp_server.server
```
*(Note: The FastAPI backend automatically launches `mcp_server.server` over MCP stdio during workflow execution.)*

### 3. Frontend (React + Vite)
```powershell
cd "D:\Retail Pricing\frontend"
npm run dev
```
Frontend URL: `http://localhost:5173`

---

## Running Automated Tests

```powershell
& "D:\Retail Pricing\.venv\Scripts\python.exe" -m pytest backend/tests -v
```
