import {fireEvent, render, screen} from '@testing-library/react';
import {expect, it, vi} from 'vitest';
import BillSplitDialog from './BillSplitDialog';
import {initI18n} from '../i18n';
import {formatCurrency} from '@ury/core';

async function setup() {
  await initI18n('en');
  const single = vi.fn(), multi = vi.fn();
  render(<BillSplitDialog open invoiceName="INV" currency="UGX" onOpenChange={vi.fn()} onConfirm={single} onConfirmMulti={multi}
    items={['Chicken','Rice'].map((name,i)=>({name,item_name:name,rate:49000,amount:49000,qty:1,custom_is_shareable:1-i}))}/>);
  return {single,multi};
}
it.each([['½',2],['⅓',3],['¼',4]] as const)('submits exact %s shares', async (glyph,d) => {
  const {single,multi} = await setup();
  const pills = screen.getAllByRole('button',{name:glyph});
  expect(pills[1]).toBeDisabled();
  fireEvent.click(pills[0]);
  fireEvent.click(screen.getByRole('button',{name:/confirm split/i}));
  const move = {name:'Chicken',qty:Math.floor(10000/d)/10000,share:'1/'+d};
  if(d===2) expect(single).toHaveBeenCalledWith(expect.objectContaining({itemsToMove:[move]}));
  else expect(multi).toHaveBeenCalledWith({mode:'manual',splits:Array.from({length:d-1},()=>[move])});
});
it('moves one serving on tap and updates the original check',async()=>{
  await setup();
  expect(document.querySelector('input[step="0.0001"]')).toBeNull();
  expect(screen.queryByText('Split to a named check')).toBeNull();
  fireEvent.click(screen.getByRole('button',{name:/1 × Chicken/}));
  expect(document.querySelector('[aria-live="polite"]')).toHaveTextContent(formatCurrency(49000,'UGX'));
  expect(screen.getByRole('spinbutton',{name:/Chicken/})).toHaveAttribute('step','1');
});
it('moves through tabs in RTL and previews rounding only for thirds',async()=>{
  await setup();
  const tabs=screen.getAllByRole('tab');
  expect(tabs.map(tab=>tab.id)).toEqual(['split-manual','split-by_seat','split-even']);
  document.dir='rtl';
  try {
    fireEvent.keyDown(tabs[0],{key:'ArrowRight'});
    expect(tabs[2]).toHaveFocus();
    expect(screen.queryByText(/rounding/i)).toBeNull();
    fireEvent.change(screen.getByRole('spinbutton'),{target:{value:'3'}});
    expect(screen.getByText(formatCurrency(32668,'UGX'))).toBeVisible();
    expect(screen.getAllByText(formatCurrency(32666,'UGX'))).toHaveLength(2);
    expect(screen.getByText(/rounding/i)).toHaveTextContent('+2');
    fireEvent.keyDown(tabs[2],{key:'Home'});
    expect(tabs[0]).toHaveFocus();
    fireEvent.keyDown(tabs[0],{key:'End'});
    expect(tabs[2]).toHaveFocus();
  } finally { document.dir=''; }
});

it.each([false,true])('routes seat-zero items according to the sharing choice (%s)',async shared=>{
  await initI18n('en');
  const multi=vi.fn();
  render(<BillSplitDialog open invoiceName="INV" currency="UGX" onOpenChange={vi.fn()} onConfirm={vi.fn()} onConfirmMulti={multi}
    items={[0,0,1,2].map((seat,i)=>({name:String(i),item_name:'Dish '+i,amount:7,rate:7,qty:1,custom_is_shareable:i===0?1:0,custom_seat_no:seat}))}/>);
  fireEvent.click(screen.getByRole('tab',{name:/seat/i}));
  if(shared) {
    fireEvent.click(screen.getByRole('button',{name:'Share equally'}));
    expect(screen.getByText(/Stays whole/)).toBeVisible();
  }
  fireEvent.click(screen.getByRole('button',{name:'Confirm split'}));
  expect(multi).toHaveBeenCalledWith(shared?{mode:'manual',splits:[[{name:'0',qty:0.5,share:'1/2'},{name:'3',qty:1}]]}:{mode:'by_seat'});
});

it.each([false,true])('sends trimmed guest labels for the selected checks (%s)',async multiple=>{
  const {single,multi}=await setup();
  fireEvent.click(screen.getByRole('button',{name:/1 × Chicken/}));
  fireEvent.click(screen.getByRole('button',{name:'Add guest'}));
  fireEvent.change(screen.getByRole('textbox',{name:'Guest name'}),{target:{value:'  Jo  '}});
  if(multiple) fireEvent.click(screen.getAllByRole('button',{name:'⅓'})[0]);
  fireEvent.click(screen.getByRole('button',{name:'Confirm split'}));
  if(multiple) expect(multi).toHaveBeenCalledWith(expect.objectContaining({mode:'manual',guestLabels:['Jo',null]}));
  else expect(single).toHaveBeenCalledWith(expect.objectContaining({itemsToMove:[{name:'Chicken',qty:1}],guestLabel:'Jo'}));
});
