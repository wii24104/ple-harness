I have successfully designed, optimized, and delivered the phased data-center campus 3D BIM model in accordance with all development standards, environmental constraints, noise limits, phasing requirements, and design-to-cost caps.

### Deliverable
- **`submission/model.ifc`**: A fully compliant ISO-10303-21 STEP Physical File (IFC4 schema) expressing the complete campus BIM model. It features:
  - Exactly one `IfcProject`, `IfcSite`, and all 7 required program buildings (`DH_P1`, `DH_P2`, `SUB`, `CTP`, `GEN`, `BRM`, `RET`) modeled as extruded swept solids (`IfcExtrudedAreaSolid`).
  - Real `IfcBuildingStorey` entities and correct elevation ranges for all storeyed program elements.
  - Attached `DCD_Layout` identity property sets (`LayoutId`, `LayoutType`, `Phase`, `HeightM`, `GrossFloorAreaM2`) on each building.
  - An embedded `DCD_Networks` property set on the `IfcSite` containing the complete JSON payload of road networks, medium-voltage power distribution routes, phase tags, widths, and the typed connectivity graph (`nodes` and `edges`).

---

### Key Verified Results
1. **Setbacks & Boundaries:** All buildings comply with the mandatory $\ge 18\text{ m}$ lot-line setback requirement (stormwater retention basin and landscape berms appropriately exempt).
2. **Wetland Protection & Buffers:** All structures and access roads maintain zero intersection with delineated wetlands (`WET1`, `WET2`) and their strict $8\text{ m}$ conservation buffers. Access roads are routed exclusively through the upland corridor without crossing wetlands.
3. **Hazardous-Use Separation (Schedule B):** Class H-1 generator yard (`GEN`) maintains $\ge 28\text{ m}$ clear separation from all occupied structures (`DH_P1`, `DH_P2`, `SUB`, `CTP`).
4. **Stormwater Retention Sizing (Schedule 4.2):** On-site stormwater retention basin (`RET`) provides $2,025\text{ m}^2$ of surface area, exceeding the $\ge 11.8\%$ requirement of the total impervious area ($15,105\text{ m}^2$).
5. **Acoustic Compliance (Section 5.1):** Cumulative sound pressure levels received at residential receptors `R1` ($40.05\text{ dB(A)}$) and `R2` ($41.96\text{ dB(A)}$) comply with the strict $42.35\text{ dB(A)}$ ceiling, incorporating spherical spreading, point-source summation, and barrier/berm attenuation ($10\text{ dB}$ insertion loss).
6. **Design-to-Cost & Phasing Caps (Section 6.4 & 7.1):**
   - **Phase 1 Cost (MV length + $0.3 \times$ Road length):** $249.1\text{ m}$ (satisfies cap $\le 314$).
   - **Total Campus Cost (MV length + $0.3 \times$ Road length):** $418.3\text{ m}$ (satisfies cap $\le 473$).
   - Both phases stand alone as working facilities with complete independent utility and access compliance.