# -*- coding: utf-8 -*-
"""
Created on Thu Oct 12 09:41:01 2023

@author: bkashuba
"""

import pandas as pd
from pandas import ExcelWriter
from datetime import datetime
import numpy as np

import tempfile
import os
from io import StringIO
from azure.storage.blob import BlobServiceClient, BlobClient, BlobLeaseClient
from dotenv import load_dotenv

today = datetime.today().strftime('%m%d%Y')

# Load the dataframes


def load_data():
    from dotenv import load_dotenv

load_dotenv()

# Connect to Azure Blob Storage
# Consider using environment variables or a config file for secrets
connectionString1 = os.getenv("AZURE_STORAGE_CONNECTION_STRING")

blobConnect = BlobServiceClient.from_connection_string(connectionString1)
OSContainer = "outsourcing-inputs"
OSopContainer = "outsourcing-op"
OSErrorContainer = "outsourcing-empty-op"
OSConnect = blobConnect.get_container_client(OSContainer)

#inputs blob load
bomBlob = "customsearch_os_bom_components.csv"
reorderBlob = "customsearch_os_reorder_screen_albany.csv"
vendorchargesBlob = "customsearch_os_vendors_chargers.csv"

os_bom_client = OSConnect.get_blob_client(bomBlob)
os_reorder_client = OSConnect.get_blob_client(reorderBlob)
os_vendor_charges_client = OSConnect.get_blob_client(vendorchargesBlob)

#get data from blob

os_bom_data = os_bom_client.download_blob().content_as_text()
os_reorder_data = os_reorder_client.download_blob().content_as_text()
os_vendor_charges_data = os_vendor_charges_client.download_blob().content_as_text()

#load df
BOMdf = pd.read_csv(StringIO(os_bom_data))
OSdf  = pd.read_csv(StringIO(os_reorder_data))
Vendor_df  = pd.read_csv(StringIO(os_vendor_charges_data))

# BOMdf = pd.read_csv(r'S:\USA Sealing Team Folder\USA Sealing Inc\Brett\Python\Purchasing\OutSourcing\BOM_Components.csv')
# OSdf = pd.read_csv(r'S:\USA Sealing Team Folder\USA Sealing Inc\Brett\Python\Purchasing\OutSourcing\OS_Reorder.csv')
# Vendor_df = pd.read_csv(r'S:\USA Sealing Team Folder\USA Sealing Inc\Brett\Python\Purchasing\OutSourcing\OS_Vendors.csv')

# format data for calculations
OSdf['Quantity Available'] = pd.to_numeric(OSdf['Quantity Available'], errors='coerce')
OSdf['On Order'] = pd.to_numeric(OSdf['On Order'], errors='coerce')
OSdf['In Transit Qty'] = pd.to_numeric(OSdf['In Transit Qty'], errors='coerce')
OSdf['SKU Backlog'] = pd.to_numeric(OSdf['SKU Backlog'], errors='coerce')
OSdf['Build Point'] = pd.to_numeric(OSdf['Build Point'], errors='coerce')


###   Calculating Order Quantities ###

# Calculate if the product needs to be ordered, TRUE if yes, FALSE if no
OSdf['Need to Process'] = (OSdf['Quantity Available'] + OSdf['On Order'] + OSdf['In Transit Qty'] - OSdf['SKU Backlog']) < OSdf['Build Point']

# If 'Need to Process' is true, then calculate the qty that needs to be processed.
def calculate_qty_from_sales(row):
    if row['Need to Process']:
        qty_from_sales = float(row['Preferred Stock Level']) - (row['Quantity Available'] + row['On Order'] + row['In Transit Qty'] - row['SKU Backlog'])
        qty_from_sales = max(qty_from_sales, row['MOQ'])
        remainder = qty_from_sales % row['Reorder Multiple']
        if remainder != 0:
            qty_from_sales += row['Reorder Multiple'] - remainder
        return qty_from_sales
    else:
        return 0

OSdf['Qty from Sales'] = OSdf.apply(calculate_qty_from_sales, axis=1)

###   Bring Qty to Process into BOM File   ###

# Set the index of both dataframes to the columns you want to join on
BOMdf = BOMdf.set_index('Name')
OSdf = OSdf.set_index('SKU')

# Join the dataframes
filBOM = BOMdf.join(OSdf[['Qty from Sales']], how='inner')

# Reset the index
filBOM = filBOM.reset_index() 
OSdf = OSdf.reset_index()

# Add a new column 'Component Status'. If a Component exists in OSdf, then it is an assembly and not a charge.
filBOM['Component Status'] = filBOM['Component'].apply(lambda x: 'Item' if x in OSdf['SKU'].values else 'Charge')

# Create a new column 'Int Demand' and initialize it to 0
filBOM['Int Demand'] = 0

# Iterate over the rows of the filBOM DataFrame
for i, row in filBOM.iterrows():
    # Get the value in the 'Name' column for this row
    index_value = row['Name']

    # Calculate the sum of 'Qty from Sales' for all rows where 'Component' is equal to index_value
    sum_value = filBOM.loc[filBOM['Component'] == index_value, 'Qty from Sales'].sum()

    # Set the value of 'Int Demand' for this row to sum_value
    filBOM.at[i, 'Int Demand'] = sum_value

# Add Int Demand to Qty from Sales to get Total Demand for SKUs   
filBOM['Total Demand'] = filBOM['Int Demand'] + filBOM['Qty from Sales']


# Remove items we don't need processed
filBOM = filBOM[filBOM['Total Demand'] != 0]

# Split into two DFs based on component type
PurchasesDF = filBOM[filBOM['Component Status'] == "Charge"]
TOdf = filBOM[filBOM['Component Status'] == "Item"]

# TOdf.to_csv(r"S:\USA Sealing Team Folder\USA Sealing Inc\Brett\Python\Purchasing\OutSourcing\whats_todf.csv")



# Bring in/calculate necessary fields to OSPO df for OSPO import template. This will find the name of each vendor for the OS Charges
PurchasesDF = pd.merge(PurchasesDF, Vendor_df[['Name', 'Vendor', 'Purchase Price']], left_on='Component', right_on='Name', how='left')

# Export PurchasesDF to a CSV file
PurchasesDF.to_csv('PurchasesDF.csv', index=False)


PurchasesDF = PurchasesDF.drop('Name_y', axis=1)
PurchasesDF = PurchasesDF.drop(['BoM Quantity', 'Item Source', 'Qty from Sales', 'Component Status', 'Int Demand'], axis=1)
PurchasesDF = PurchasesDF.rename(columns={'index': 'Assembly', 'Component': 'Item', 'Total Demand': 'Quantity'})
PurchasesDF['Amount'] = PurchasesDF['Quantity'] * PurchasesDF['Purchase Price']

# Naming Sequence for External ID
PurchasesDF['External ID'] = today + '-P' + (PurchasesDF.groupby('Vendor').ngroup() + 1).astype(str)

# Remove unnecessary columns from PurchasesDF
PurchasesDF = PurchasesDF.drop("Requires Full Parent", axis=1)

# Remove unnecessary columns from TOdf
TOdf = TOdf.drop(['Item Source', 'Qty from Sales', 'Int Demand'], axis=1)

# Each item in TOdf also has components that need to be transferred, the components are in the row next to the processed part in TOdf
# this here creates a unique list of processed parts and components, listing the total demand for each part/component
TOfinalDF = pd.DataFrame(columns=['Item', 'Quantity', 'BoM Quantity', 'Component Status'])
# appended_items = set()
appended_items = []
quants = []
bom_quants = []
comp_stats = []

# Append unique values from the 'index' column
# for _, row in TOdf.iterrows():
#     new_row = {'Item': row['index'], 'Quantity': row['Total Demand'], 'BoM Quantity': row['BoM Quantity'], 'Component Status': row['Component Status']}
#     if new_row['Item'] not in appended_items:
#         TOfinalDF = TOfinalDF.append(new_row, ignore_index=True)
#         appended_items.add(new_row['Item'])

# Append unique values from the 'Component' column
for _, row in TOdf.iterrows():
    new_row = {'Item': row['Component'], 'Quantity': row['Total Demand'], 'BoM Quantity': row['BoM Quantity'], 'Component Status': row['Component Status']}
    if new_row['Item'] not in appended_items:
        # TOfinalDF = TOfinalDF.append(new_row, ignore_index=True)
        # appended_items.add(new_row['Item'])
        appended_items.append(new_row['Item'])
        quants.append(row['Total Demand'])
        bom_quants.append(row['BoM Quantity'])
        comp_stats.append(row['Component Status'])

TOfinalDF['Item'] = pd.Series(appended_items)
TOfinalDF['Quantity'] = pd.Series(quants)
TOfinalDF['BoM Quantity'] = pd.Series(bom_quants)
TOfinalDF['Component Status'] = pd.Series(comp_stats)

# Bring in To and From Locations
TOfinalDF = pd.merge(TOfinalDF, OSdf[['SKU','From Location', 'To Location']], left_on='Item', right_on='SKU', how='left')

# TOfinalDF.to_csv(r"S:\USA Sealing Team Folder\USA Sealing Inc\Brett\Python\Purchasing\OutSourcing\debug.csv")

# Multiply the qty of components by BOM Quantity. Corrects for ZCLN/ZUSA pack size discrepancy
TOfinalDF.loc[TOfinalDF['From Location'] == 'Fix - Albany', 'Quantity'] = TOfinalDF['Quantity'] * TOfinalDF['BoM Quantity']
TOfinalDF['Quantity'] = np.ceil(TOfinalDF['Quantity'])
TOfinalDF = TOfinalDF.drop(["SKU", "BoM Quantity", "Component Status"], axis=1)
 
# External ID naming sequence
TOfinalDF['External ID'] = today + '-T' + (TOfinalDF.groupby(TOfinalDF['From Location'] + TOfinalDF['To Location']).ngroup() + 1).astype(str)

# Generate Line ID, Increase count by 1 for each identical External ID
TOfinalDF['Line ID'] = TOfinalDF.groupby('External ID').cumcount() + 1

# Sort by External ID
TOfinalDF = TOfinalDF.sort_values(by='External ID')

# Remove duplicate rows based on the 'Item' column
TOfinalDF = TOfinalDF.drop_duplicates(subset='Item')
    
# Export to Excel
list_dfs = [PurchasesDF,TOfinalDF]
sheet_names = ['Place OS PO','TOs']

# def save_xls(list_dfs, xls_path, sheet_names):
#     with ExcelWriter(xls_path) as writer:
#         for df, sheet_name in zip(list_dfs, sheet_names):
#             df.to_excel(writer, sheet_name, index=False)

# save_xls(list_dfs, 'OS.xlsx', sheet_names)

with tempfile.NamedTemporaryFile(delete=False) as temp_file:
    PurchasesDF.to_csv(temp_file.name,index=False)
    outputPath = temp_file.name

uploadBlobClient = blobConnect.get_blob_client(container=OSopContainer, blob = "Place OS PO_albany.csv")
with open(file=outputPath,mode="rb") as outputData:
    uploadBlobClient.upload_blob(outputData, overwrite=True)


with tempfile.NamedTemporaryFile(delete=False) as temp_file:
    TOfinalDF.to_csv(temp_file.name,index=False)
    outputPath = temp_file.name

uploadBlobClient = blobConnect.get_blob_client(container= OSopContainer, blob = "TOs_albany.csv")
with open(file=outputPath,mode="rb") as outputData:
    uploadBlobClient.upload_blob(outputData, overwrite=True)
