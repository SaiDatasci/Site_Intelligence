import sqlite3

try:
    conn = sqlite3.connect('data/site_intelligence.sqlite3')
    cursor = conn.cursor()
    
    # 1. Seed crosswalk map row
    cursor.execute("""
        INSERT OR REPLACE INTO mesh_cause_map (mesh_ui, source_id, cause_code, icd11_code, match_tier) 
        VALUES ('D003920', 'WHO_GHE_DEMO', 'GHE_DEMO_AD', '5A50', 'EXACT');
    """)
    
    # 2. Bind country prevalence metrics with the exact database columns
    cursor.execute("""
        INSERT OR REPLACE INTO prevalence_estimate (country_iso, mesh_ui, source_id, year, value, lower_bound, upper_bound) 
        VALUES ('ES', 'D003920', 'WHO_GHE_DEMO', 2021, 1180.0, 944.0, 1475.0);
    """)
    
    conn.commit()
    print("Database Update Complete: Diabetes epidemiology metrics successfully staged in production!")
except Exception as e:
    print(f"Database insertion failed: {e}")
finally:
    conn.close()
